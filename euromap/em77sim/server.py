"""EUROMAP 77 (OPC 40077) OPC UA simulator.

Loads the companion-spec nodesets from NODESET_DIR, creates MACHINE_COUNT instances
of IMM_MES_InterfaceType and runs a simple job lifecycle on each one:

    setup (MachineMode SETUP, JobStatus SET_UP_ACTIVE)
      -> production (AUTOMATIC, JOB_IN_PRODUCTION): cycle/part/box counters, cycle times
      -> occasional interruptions (MANUAL, JOB_INTERRUPTED, StandstillReasonId)
      -> job finished (JOB_FINISHED) once NominalParts good parts are made -> next job

Variables are addressed by browse-name path below the machine object, e.g.
"Jobs/ActiveJobValues/JobCycleCounter". Missing paths are ignored, so optional
nodes that a nodeset revision doesn't define don't break anything.
Run with LOG_LEVEL=DEBUG to list every variable in an instance.
"""

import asyncio
import dataclasses
import logging
import os
import random
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from asyncua import Server, ua

NODESET_DIR = Path(os.getenv("NODESET_DIR", "/nodesets"))
ENDPOINT = os.getenv("ENDPOINT", "opc.tcp://0.0.0.0:4840/em77/")
MACHINE_COUNT = int(os.getenv("MACHINE_COUNT", "1"))
CYCLE_SECONDS = float(os.getenv("CYCLE_SECONDS", "10"))
SCRAP_RATE = float(os.getenv("SCRAP_RATE", "0.03"))
DOWNTIME_CHANCE = float(os.getenv("DOWNTIME_CHANCE", "0.02"))
JOB_PARTS = int(os.getenv("JOB_PARTS", "500"))
BOX_PARTS = int(os.getenv("BOX_PARTS", "50"))
SETUP_CYCLES = int(os.getenv("SETUP_CYCLES", "3"))
TEST_SAMPLE_EVERY = int(os.getenv("TEST_SAMPLE_EVERY", "50"))
# Late telemetry: chance that a CycleParametersEvent is held back and delivered
# LATE_EVENT_DELAY seconds later, still carrying its original event Time.
LATE_EVENT_CHANCE = float(os.getenv("LATE_EVENT_CHANCE", "0"))
LATE_EVENT_DELAY = float(os.getenv("LATE_EVENT_DELAY", "45"))

EM77_URI = os.getenv("EM77_URI", "http://opcfoundation.org/UA/PlasticsRubber/IMM2MES/")
GENERAL_TYPES_URI = "http://opcfoundation.org/UA/PlasticsRubber/GeneralTypes/"
EVENT_TYPES = [
    "CycleParametersEventType",       # every production cycle
    "MachineModeChangeLogType",       # MachineMode changes
    "StandstillReasonLogType",        # interruptions
    "ProductionStatusChangeLogType",  # ProductionStatus changes
]
IMM_TYPE_NAME = "IMM_MES_InterfaceType"
SIM_URI = "urn:highbyte:demo:em77sim"
BASE_UA_URI = "http://opcfoundation.org/UA/"
XSD = "{http://opcfoundation.org/UA/2011/03/UANodeSet.xsd}"

# EUROMAP 83 MachineModeEnumeration
MODE_AUTOMATIC = 1
MODE_MANUAL = 3
MODE_SETUP = 4

# EUROMAP 77 JobStatusEnumeration
JOB_SET_UP_ACTIVE = 2
JOB_IN_PRODUCTION = 6
JOB_INTERRUPTED = 7
JOB_FINISHED = 8

PRODUCTS = [
    # (product, description, material, mould, cavities, customer)
    ("Cap-28mm", "28 mm screw cap", "PP H350FB", "M-1028", 8, "Acme Beverages"),
    ("Housing-A12", "Sensor housing, upper", "PA6 GF30", "M-2212", 2, "Contoso Sensors"),
    ("Clip-07", "Cable clip 7 mm", "POM C9021", "M-3007", 16, "Northwind Electric"),
    ("Lens-Cover", "Lamp lens cover", "PC LED2245", "M-4410", 4, "Fabrikam Lighting"),
]
# EUROMAP 83 ProductionStatusEnumeration
PS_NO_PRODUCTION = 1
PS_START_UP = 2
PS_PRODUCTION = 4

# EUROMAP 83 CycleQualityEnumeration / EventOriginatorEnumeration
CQ_GOOD, CQ_BAD, CQ_TEST_SAMPLE = 0, 1, 2
ORIGIN_MACHINE, ORIGIN_OPERATOR = 1, 2

STANDSTILL_REASONS = ["MATERIAL_SHORTAGE", "MOULD_CLEANING", "QUALITY_CHECK", "OPERATOR_BREAK"]
# reason id -> (text, EUROMAP 83 IMMMessageClassificationEnumeration value)
STANDSTILL_DETAILS = {
    "MATERIAL_SHORTAGE": ("Material shortage", 209),  # PERIPHERAL_FEEDING
    "MOULD_CLEANING": ("Mould cleaning", 105),        # IMM_MOULD
    "QUALITY_CHECK": ("Quality check", 300),          # OPERATION_QUALITY_MONITORING
    "OPERATOR_BREAK": ("Operator break", 301),        # OPERATION_MANUAL_OPERATION
}
# EUROMAP 83 LogbookEventsEnumeration values for the events this simulator emits:
# MACHINE_MODE_CHANGE, PRODUCTION_STATUS_CHANGE, STANDSTILL_REASON
SUPPORTED_LOGBOOK_EVENTS = [4, 5, 8]
PAGES = [("MAIN", "Main overview"), ("JOB", "Job data"), ("TEMP", "Temperature zones")]

TEXT = {ua.VariantType.String, ua.VariantType.LocalizedText}
DURATION = ua.NodeId(ua.ObjectIds.Duration)

log = logging.getLogger("em77sim")


def order_nodesets(directory: Path) -> list[Path]:
    """Return the nodeset files sorted so that every model comes after its dependencies."""
    models: dict[str, tuple[Path, set[str]]] = {}
    for path in sorted(directory.glob("*.xml")):
        root = ET.parse(path).getroot()
        for model in root.iter(f"{XSD}Model"):
            required = {r.get("ModelUri") for r in model.findall(f"{XSD}RequiredModel")}
            models[model.get("ModelUri")] = (path, required - {BASE_UA_URI})

    if EM77_URI not in models:
        raise SystemExit(f"No nodeset in {directory} defines {EM77_URI}. See nodesets/README.md.")
    missing = {req for _, reqs in models.values() for req in reqs} - models.keys()
    if missing:
        raise SystemExit(f"Missing required nodesets in {directory}: {', '.join(sorted(missing))}")

    ordered: list[Path] = []
    done: set[str] = set()

    def visit(uri: str, chain: tuple[str, ...] = ()) -> None:
        if uri in done:
            return
        if uri in chain:
            raise SystemExit(f"Circular nodeset dependency: {' -> '.join(chain + (uri,))}")
        path, required = models[uri]
        for req in sorted(required):
            visit(req, chain + (uri,))
        done.add(uri)
        if path not in ordered:
            ordered.append(path)

    for uri in models:
        visit(uri)
    return ordered


def load_nodeset(path: Path) -> str:
    """Return the nodeset XML without DesignToolOnly nodes.

    Newer nodesets (e.g. DI 1.05) contain parentless template nodes flagged
    DesignToolOnly="true" that are meant for modelling tools only. asyncua tries to
    import them and fails with BadParentNodeIdInvalid, so drop them first.
    """
    ET.register_namespace("", XSD.strip("{}"))
    root = ET.parse(path).getroot()
    removed = [n for n in list(root) if n.get("DesignToolOnly") == "true"]
    for node in removed:
        root.remove(node)
    if removed:
        log.info("  skipped %d DesignToolOnly node(s)", len(removed))
    return ET.tostring(root, encoding="unicode")


def _apply_index_range(dv: ua.DataValue, index_range: str) -> ua.DataValue:
    """Slice a Value read result per OPC UA Part 4 NumericRange ("a" or "a:b", inclusive)."""
    def status(code):
        return dataclasses.replace(dv, Value=ua.Variant(), StatusCode_=ua.StatusCode(code))

    if "," in index_range:  # multi-dimensional ranges: not supported here
        return status(ua.StatusCodes.BadIndexRangeInvalid)
    try:
        if ":" in index_range:
            start, end = (int(x) for x in index_range.split(":", 1))
            if start >= end:
                raise ValueError
        else:
            start = end = int(index_range)
        if start < 0:
            raise ValueError
    except ValueError:
        return status(ua.StatusCodes.BadIndexRangeInvalid)

    variant = dv.Value
    value = variant.Value if variant is not None else None
    if not isinstance(value, (bytes, bytearray, str, list)):
        return status(ua.StatusCodes.BadIndexRangeInvalid)
    if start >= len(value):
        return status(ua.StatusCodes.BadIndexRangeNoData)
    sliced = value[start:end + 1]
    return dataclasses.replace(dv, Value=ua.Variant(sliced, variant.VariantType, is_array=variant.is_array))


def enable_index_range_reads() -> None:
    """Make Read honour IndexRange (asyncua 1.1 ignores it and returns the full value).

    Java clients such as Eclipse Milo (used by HighByte Intelligence Hub) read large
    values like the binary DataType dictionaries in IndexRange fragments. With the
    range ignored, every fragment is the full dictionary, the reassembled XML is
    invalid, and no structure codecs get registered ("no codec registered for
    encodingId=...", Bad quality on every custom structure).
    """
    from asyncua.server.address_space import AttributeService

    original = AttributeService.read
    if getattr(original, "_index_range_patch", False):
        return

    def read(self, params: ua.ReadParameters):
        results = original(self, params)
        for i, rv in enumerate(params.NodesToRead):
            if rv.IndexRange and rv.AttributeId == ua.AttributeIds.Value and results[i].StatusCode.is_good():
                results[i] = _apply_index_range(results[i], rv.IndexRange)
        return results

    read._index_range_patch = True
    AttributeService.read = read


def enable_request_trace() -> None:
    """Log every client Read/Browse (TRACE_REQUESTS=1). For diagnosing client type loading."""
    from asyncua.server.internal_session import InternalSession

    trace = logging.getLogger("em77sim.trace")
    orig_read, orig_browse = InternalSession.read, InternalSession.browse
    orig_browse_next = InternalSession.browse_next

    def describe(value):
        v = value.Value.Value if value.Value is not None else None
        if isinstance(v, (bytes, bytearray, str, list)):
            return f"{type(v).__name__}[{len(v)}]"
        return repr(v)[:80]

    async def read(self, params):
        results = await orig_read(self, params)
        for rv, dv in zip(params.NodesToRead, results):
            trace.info("READ %s attr=%s range=%r -> %s %s", rv.NodeId.to_string(),
                       ua.AttributeIds(rv.AttributeId).name, rv.IndexRange,
                       dv.StatusCode.name, describe(dv))
        return results

    async def browse(self, params):
        results = await orig_browse(self, params)
        for desc, res in zip(params.NodesToBrowse, results):
            trace.info("BROWSE %s dir=%s ref=%s sub=%s mask=%s -> %s refs%s",
                       desc.NodeId.to_string(), desc.BrowseDirection.name,
                       desc.ReferenceTypeId.to_string(), desc.IncludeSubtypes, desc.NodeClassMask,
                       len(res.References or []), " +continuation" if res.ContinuationPoint else "")
        return results

    async def browse_next(self, parameters):
        results = await orig_browse_next(self, parameters)
        trace.info("BROWSE_NEXT release=%s -> %s", parameters.ReleaseContinuationPoints,
                   [len(r.References or []) for r in results])
        return results

    InternalSession.read, InternalSession.browse = read, browse
    InternalSession.browse_next = browse_next


async def remove_type_dictionaries(server: Server) -> None:
    """Remove the legacy binary DataType dictionaries of the companion namespaces.

    Clients that support both mechanisms (e.g. HighByte Intelligence Hub) prefer the
    dictionary when one exists. Intelligence Hub reads these dictionaries but never
    registers codecs from them ("no codec registered for encodingId=..."), so remove
    them and let clients use the OPC UA 1.04 DataTypeDefinitions, which are complete.
    The base Opc.Ua dictionary (namespace 0) is left alone.
    """
    for node in await server.nodes.opc_binary.get_children():
        name = await node.read_browse_name()
        if name.NamespaceIndex == 0:
            continue
        descriptions = await node.get_children()
        # unlink the descriptions from the encodings, then delete dictionary + descriptions
        for desc in descriptions:
            for ref in await desc.get_references(refs=ua.ObjectIds.HasDescription,
                                                 direction=ua.BrowseDirection.Inverse):
                await server.get_node(ref.NodeId).delete_reference(
                    desc, ua.ObjectIds.HasDescription, forward=True, bidirectional=True)
        await server.delete_nodes(descriptions + [node])
        log.info("Removed legacy type dictionary %s (%d entries)", name.Name, len(descriptions))


async def normalize_type_dictionaries(server: Server) -> None:
    """Modernize the legacy binary DataType dictionaries shipped in the nodesets.

    GeneralTypes 1.02 (OPC40083) declares string fields as opc:CharArray and imports
    the base UA namespace without a Location. Some clients (e.g. HighByte Intelligence
    Hub, which prefers the dictionary over DataTypeDefinitions) fail to build codecs
    from it. opc:String has the identical wire encoding, so this changes no values.
    """
    for node in await server.nodes.opc_binary.get_children():
        name = await node.read_browse_name()
        if name.NamespaceIndex == 0:
            continue
        xml = (await node.read_value()).decode("utf-8")
        fixed = xml.replace('TypeName="opc:CharArray"', 'TypeName="opc:String"')
        fixed = re.sub(
            r'<opc:Import\s+Namespace="http://opcfoundation\.org/UA/"\s*/>',
            '<opc:Import Namespace="http://opcfoundation.org/UA/" Location="Opc.Ua.BinarySchema.bsd"/>',
            fixed,
        )
        if fixed != xml:
            await node.write_value(ua.Variant(fixed.encode("utf-8"), ua.VariantType.ByteString))
            log.info("Normalized type dictionary %s", name.Name)


async def find_object_type(server: Server, ns_idx: int, name: str):
    stack = [server.nodes.base_object_type]
    while stack:
        node = stack.pop()
        qn = await node.read_browse_name()
        if qn.NamespaceIndex == ns_idx and qn.Name == name:
            return node
        stack.extend(await node.get_children(refs=ua.ObjectIds.HasSubtype))
    return None


async def collect_variables(node, path: str = "", seen: set | None = None) -> dict:
    """Map 'Child/Grandchild/Var' paths to variable nodes below `node`."""
    seen = set() if seen is None else seen
    found = {}
    for child in await node.get_children():
        if child.nodeid in seen:
            continue
        seen.add(child.nodeid)
        name = (await child.read_browse_name()).Name
        child_path = f"{path}/{name}" if path else name
        if await child.read_node_class() == ua.NodeClass.Variable:
            found[child_path] = child
        found.update(await collect_variables(child, child_path, seen))
    return found


class Var:
    def __init__(self, path: str, node, vtype: ua.VariantType, is_array: bool, is_duration: bool):
        self.path = path
        self.node = node
        self.vtype = vtype
        self.is_array = is_array
        self.is_duration = is_duration

    def _convert(self, value):
        if self.vtype == ua.VariantType.LocalizedText:
            return ua.LocalizedText(str(value))
        if self.vtype in (ua.VariantType.Float, ua.VariantType.Double):
            return float(value)
        if self.vtype == ua.VariantType.String:
            return str(value)
        if self.vtype == ua.VariantType.Boolean:
            return bool(value)
        return int(value)

    async def write(self, value) -> None:
        if self.is_array:
            values = value if isinstance(value, (list, tuple)) else [value]
            value = [self._convert(v) for v in values]
        else:
            value = self._convert(value)
        try:
            await self.node.write_value(ua.Variant(value, self.vtype, is_array=self.is_array))
        except Exception as exc:  # keep simulating if one node rejects a value
            log.debug("Write to %s failed: %s", self.path, exc)


async def event_field_types(etype) -> dict:
    """Map field name -> VariantType for an event type and its supertypes.

    asyncua derives event field types from the type node's default *value*; fields
    whose default is empty end up as VariantType.Null and are always sent as null
    (e.g. StandstillReasonId, JobName, BoxId). Resolve them from the DataType instead.
    """
    types, node = {}, etype
    while node is not None and node.nodeid != ua.NodeId(ua.ObjectIds.BaseEventType):
        for child in await node.get_children():
            if await child.read_node_class() != ua.NodeClass.Variable:
                continue
            name = (await child.read_browse_name()).Name
            try:
                types.setdefault(name, await child.read_data_type_as_variant_type())
            except Exception:
                pass
        parents = await node.get_referenced_nodes(
            refs=ua.ObjectIds.HasSubtype, direction=ua.BrowseDirection.Inverse
        )
        node = parents[0] if parents else None
    return types


class Emitter:
    """Emits one EUROMAP event type for one machine.

    asyncua only delivers an event to subscriptions on the node that emitted it, so
    each event is emitted twice: on the machine object (for clients subscribed to
    IMM_xx) and on the Server object (for clients subscribed to Server, i=2253).
    The Server-side generator is shared by all machines, hence the lock.
    """

    _lock = asyncio.Lock()

    def __init__(self, machine_gen, server_gen, source_node, source_name: str, field_types: dict):
        self.gens = [machine_gen, server_gen]
        self.source_node = source_node
        self.source_name = source_name
        for gen in self.gens:
            for name, vtype in gen.event.data_types.items():
                if vtype == ua.VariantType.Null and name in field_types:
                    gen.event.data_types[name] = field_types[name]

    async def emit(self, message: str, severity: int, time: datetime | None = None, **fields) -> None:
        """Trigger the event. `time` sets the event Time (default: now); ReceiveTime is always now."""
        async with self._lock:
            for gen in self.gens:
                gen.event.SourceNode = self.source_node
                gen.event.SourceName = self.source_name
                gen.event.Severity = severity
                for name, value in fields.items():
                    setattr(gen.event, name, value)
                try:
                    await gen.trigger(time_attr=time, message=message)
                except Exception as exc:
                    log.warning("%s: emitting %s failed: %s", self.source_name, message, exc)


class Machine:
    ACTIVE = "Jobs/ActiveJob/"
    VALUES = "Jobs/ActiveJobValues/"
    CONTROL = "MachineMESStatus/ProductionControl/"

    def __init__(self, name: str, number: int):
        self.name = name
        self.number = number
        self.late_tasks: set = set()
        self.vars: dict[str, Var] = {}
        self.events: dict[str, Emitter] = {}
        self.machine_cycles = 0
        self.job_number = 0
        self.job_cycles = 0
        self.state = "setup"
        self.state_cycles = 0
        self.mode = None
        self.production_status = None
        self.last_cycle_time = 0.0

    # ---- plumbing --------------------------------------------------------------------

    async def init_events(
        self, server: Server, obj, event_types: dict, server_gens: dict, field_types: dict
    ) -> None:
        for name, etype in event_types.items():
            machine_gen = await server.get_event_generator(etype, obj)
            self.events[name] = Emitter(
                machine_gen, server_gens[name], obj.nodeid, self.name, field_types[name]
            )

    async def emit(self, event_type: str, message: str, severity: int = 100,
                   time: datetime | None = None, **fields) -> None:
        emitter = self.events.get(event_type)
        if emitter is not None:
            await emitter.emit(f"{self.name}: {message}", severity, time=time, **fields)

    def emit_late(self, event_type: str, message: str, severity: int, time: datetime,
                  delay: float, **fields) -> None:
        """Deliver an event `delay` seconds from now, keeping its original event Time."""
        async def deliver():
            await asyncio.sleep(delay)
            log.info("%s: delivering late %s (event time %s, %.0f s late)",
                     self.name, message, time.isoformat(timespec="seconds"), delay)
            await self.emit(event_type, f"{message} (late)", severity, time=time, **fields)

        task = asyncio.create_task(deliver())
        self.late_tasks.add(task)  # keep a reference until it has run
        task.add_done_callback(self.late_tasks.discard)

    async def set_mode(self, mode: int, originator: int = ORIGIN_MACHINE) -> None:
        if mode == self.mode:
            return
        old, self.mode = self.mode, mode
        await self.set("MachineStatus/MachineMode", mode)
        await self.emit(
            "MachineModeChangeLogType", f"machine mode {old} -> {mode}", 200,
            OldMachineMode=old if old is not None else 0, NewMachineMode=mode,
            EventOriginator=originator, JobCycleCounter=self.job_cycles,
        )

    async def set_production_status(self, status: int, originator: int = ORIGIN_MACHINE) -> None:
        if status == self.production_status:
            return
        old, self.production_status = self.production_status, status
        await self.set_many({
            self.CONTROL + "ProductionStatus": status,
            self.CONTROL + "AutomaticRunEnabled": status == PS_PRODUCTION,
        })
        await self.emit(
            "ProductionStatusChangeLogType", f"production status {old} -> {status}", 200,
            OldProductionStatus=old if old is not None else 0, NewProductionStatus=status,
            EventOriginator=originator, JobCycleCounter=self.job_cycles,
        )

    async def write_raw(self, path: str, value, vtype: ua.VariantType, is_array: bool = False) -> None:
        """Write to a node by path with an explicit type (structures, enums, arrays)."""
        node = self.nodes.get(path)
        if node is None:
            log.debug("%s: %s not found", self.name, path)
            return
        try:
            await node.write_value(ua.Variant(value, vtype, is_array=is_array))
        except Exception as exc:
            log.warning("%s: write to %s failed: %s", self.name, path, exc)

    async def make_struct(self, path: str, **fields):
        """Build an instance of the structure DataType of the node at `path`."""
        node = self.nodes.get(path)
        if node is None:
            return None
        cls = ua.extension_objects_by_datatype.get(await node.read_data_type())
        if cls is None:
            log.warning("%s: no structure class for %s", self.name, path)
            return None
        types = {f.name: f.type for f in dataclasses.fields(cls)}
        obj = cls()
        for name, value in fields.items():
            if types.get(name) is ua.LocalizedText and not isinstance(value, ua.LocalizedText):
                value = ua.LocalizedText(str(value))
            setattr(obj, name, value)
        return obj

    async def write_struct(self, path: str, items) -> None:
        """Write one structure (dict of fields) or an array of them (list of dicts)."""
        if isinstance(items, list):
            value = [await self.make_struct(path, **fields) for fields in items]
            if None in value:
                return
            await self.write_raw(path, value, ua.VariantType.ExtensionObject, is_array=True)
        else:
            value = await self.make_struct(path, **items)
            if value is not None:
                await self.write_raw(path, value, ua.VariantType.ExtensionObject)

    async def init_static_values(self) -> None:
        """Values that never change: fill every node the IMM_MES_InterfaceType model checks."""
        await self.write_raw("MachineInformation/ComponentName",
                             ua.LocalizedText(f"IMM {self.number:02d}"), ua.VariantType.LocalizedText)
        await self.write_raw("MachineInformation/SupportedLogbookEvents",
                             SUPPORTED_LOGBOOK_EVENTS, ua.VariantType.Int32, is_array=True)
        await self.write_struct("MachineConfiguration/PageDirectory",
                                [{"Id": pid, "Title": title} for pid, title in PAGES])
        await self.write_struct("MachineMESConfiguration/StandstillReasons", [
            {"Id": rid, "Text": STANDSTILL_DETAILS[rid][0], "LockedByMES": False}
            for rid in STANDSTILL_REASONS
        ])
        await self.write_raw("ProductionDatasetManagement/ProductionDatasetTransfer/ClientProcessingTimeout",
                             60000.0, ua.VariantType.Double)  # Duration, ms
        await self.write_dataset_info("ProductionDatasetManagement/ProductionDatasetInPreparationStatus/Information")
        await self.set_standstill_message(None)

    async def write_dataset_info(self, path: str, product: str = "", mould: str = "",
                                 cavities: int = 0) -> None:
        now = datetime.now(timezone.utc)
        await self.write_struct(path, {
            "Name": f"{product}.ds" if product else "",
            "Description": f"Dataset for {product} on {mould}" if product else "",
            "MESId": "",
            "CreationTimestamp": now,
            "LastModificationTimestamp": now,
            "LastSaveTimestamp": now,
            "UserName": "operator" if product else "",
            "Components": [],
            "Manufacturer": "SimCo Plastics Machinery",
            "SerialNumber": f"SIM-{self.number:04d}",
            "Model": "IMM-Sim 2000",
            "ControllerName": "SimController",
            "UserMachineName": f"Press {self.number:02d}",
            "LocationName": f"Hall 1 / Line {self.number}",
            "ProductName": [product] if product else [],
            "MouldId": mould,
            "NumCavities": cavities,
        })

    async def set_standstill_message(self, reason: str | None) -> None:
        text, classification = STANDSTILL_DETAILS.get(reason, ("", 0))
        base = "MachineMESStatus/StandstillMessage/"
        await self.write_raw(base + "Id", reason or "", ua.VariantType.String)
        await self.write_raw(base + "Message", ua.LocalizedText(text), ua.VariantType.LocalizedText)
        await self.write_raw(base + "Classification", classification, ua.VariantType.Int32)
        await self.write_raw(base + "Severity", 300 if reason else 0, ua.VariantType.UInt16)

    async def init(self, obj) -> None:
        self.nodes = await collect_variables(obj)
        for path, node in self.nodes.items():
            try:
                vtype = await node.read_data_type_as_variant_type()
                is_array = await node.read_value_rank() >= 0
                is_duration = await node.read_data_type() == DURATION
            except Exception:
                continue  # structures / abstract types: leave them alone
            var = Var(path, node, vtype, is_array, is_duration)
            self.vars[path] = var
            log.debug("%s: %s (%s%s)", self.name, path, vtype.name, "[]" if is_array else "")
        log.info("%s: %d variables found", self.name, len(self.vars))

        # Nodeset defaults leave whitespace in string variables; blank them.
        for var in self.vars.values():
            if var.vtype == ua.VariantType.String:
                await var.write([] if var.is_array else "")

        await self.set_many({
            "MachineInformation/Manufacturer": "SimCo Plastics Machinery",
            "MachineInformation/Model": "IMM-Sim 2000",
            "MachineInformation/ProductCode": "IMM-SIM-2000",
            "MachineInformation/SerialNumber": f"SIM-{self.number:04d}",
            "MachineInformation/ControllerName": "SimController",
            "MachineInformation/HardwareRevision": "A",
            "MachineInformation/SoftwareRevision": "1.0.0",
            "MachineInformation/DeviceRevision": "1.0",
            "MachineConfiguration/UserMachineName": f"Press {self.number:02d}",
            "MachineConfiguration/LocationName": f"Hall 1 / Line {self.number}",
            "MachineInformation/RevisionCounter": 0,
            "MachineStatus/IsPresent": True,
        })
        await self.init_static_values()
        await self.start_job()

    async def set(self, path: str, value) -> None:
        var = self.vars.get(path)
        if var is not None:
            if var.is_duration and isinstance(value, float):
                value = value * 1000  # seconds -> Duration (ms)
            await var.write(value)

    async def set_many(self, values: dict) -> None:
        for path, value in values.items():
            await self.set(path, value)

    # ---- job lifecycle --------------------------------------------------------------

    async def start_job(self) -> None:
        self.job_number += 1
        product, description, material, mould, cavities, customer = random.choice(PRODUCTS)
        self.cavities = cavities
        self.job = f"JOB-{self.number:02d}-{self.job_number:04d}"
        self.box_number = 0
        self.job_cycles = self.job_parts = self.job_good = self.job_bad = self.job_samples = 0
        self.cycle_time_sum = 0.0
        self.state, self.state_cycles = "setup", SETUP_CYCLES
        log.info("%s: setting up %s (%s, %d cavities)", self.name, self.job, product, cavities)

        await self.set_many({
            self.ACTIVE + "JobName": self.job,
            self.ACTIVE + "JobDescription": f"{JOB_PARTS} x {product}",
            self.ACTIVE + "CustomerName": customer,
            self.ACTIVE + "ProductName": [product],
            self.ACTIVE + "ProductDescription": [description],
            self.ACTIVE + "Material": [material],
            self.ACTIVE + "MouldId": mould,
            self.ACTIVE + "NumCavities": cavities,
            self.ACTIVE + "NominalParts": JOB_PARTS,
            self.ACTIVE + "NominalBoxParts": BOX_PARTS,
            self.ACTIVE + "ExpectedCycleTime": CYCLE_SECONDS,
            self.ACTIVE + "ProductionDatasetName": f"{product}.ds",
            self.ACTIVE + "ProductionDatasetDescription": f"Dataset for {product} on {mould}",
            self.VALUES + "CurrentLotName": f"LOT-{self.job_number:04d}",
            self.VALUES + "JobCycleCounter": 0,
            self.VALUES + "JobPartsCounter": 0,
            self.VALUES + "JobGoodPartsCounter": 0,
            self.VALUES + "JobBadPartsCounter": 0,
            self.VALUES + "JobTestSamplesCounter": 0,
            self.VALUES + "AverageCycleTime": 0.0,
            self.VALUES + "LastCycleTime": 0.0,
            self.VALUES + "JobStatus": JOB_SET_UP_ACTIVE,
            "MachineMESStatus/StandstillReasonId": "",
        })
        await self.write_dataset_info(
            "ProductionDatasetManagement/ActiveProductionDatasetStatus/Information",
            product, mould, cavities,
        )
        await self.set_standstill_message(None)
        await self.set_mode(MODE_SETUP, ORIGIN_OPERATOR)
        await self.set_production_status(PS_START_UP, ORIGIN_OPERATOR)
        await self.new_box()

    async def new_box(self) -> None:
        self.box_number += 1
        self.box_cycles = self.box_parts = self.box_good = self.box_bad = self.box_samples = 0
        await self.set_many({
            self.VALUES + "BoxId": f"{self.job}-B{self.box_number:03d}",
            self.VALUES + "BoxCycleCounter": 0,
            self.VALUES + "BoxPartsCounter": 0,
            self.VALUES + "BoxGoodPartsCounter": 0,
            self.VALUES + "BoxBadPartsCounter": 0,
            self.VALUES + "BoxTestSamplesCounter": 0,
        })

    async def enter_production(self) -> None:
        self.state = "production"
        await self.set_many({
            self.VALUES + "JobStatus": JOB_IN_PRODUCTION,
            "MachineMESStatus/StandstillReasonId": "",
        })
        await self.set_standstill_message(None)
        await self.set_mode(MODE_AUTOMATIC, ORIGIN_OPERATOR)
        await self.set_production_status(PS_PRODUCTION)

    async def tick(self) -> None:
        if self.state == "setup":
            self.state_cycles -= 1
            if self.state_cycles <= 0:
                await self.enter_production()
            return

        if self.state == "interrupted":
            self.state_cycles -= 1
            if self.state_cycles <= 0:
                log.info("%s: resuming production", self.name)
                await self.enter_production()
            return

        if self.state == "finished":
            await self.start_job()
            return

        if random.random() < DOWNTIME_CHANCE:
            reason = random.choice(STANDSTILL_REASONS)
            self.state, self.state_cycles = "interrupted", random.randint(3, 12)
            log.info("%s: interrupted (%s) for %d cycles", self.name, reason, self.state_cycles)
            await self.set_many({
                self.VALUES + "JobStatus": JOB_INTERRUPTED,
                "MachineMESStatus/StandstillReasonId": reason,
            })
            await self.set_standstill_message(reason)
            await self.set_mode(MODE_MANUAL, ORIGIN_OPERATOR)
            await self.set_production_status(PS_NO_PRODUCTION)
            await self.emit(
                "StandstillReasonLogType", f"standstill {reason}", 300,
                StandstillReasonId=reason, EventOriginator=ORIGIN_OPERATOR,
                JobCycleCounter=self.job_cycles,
            )
            return

        await self.produce_cycle()

    async def produce_cycle(self) -> None:
        cycle_time = CYCLE_SECONDS * random.uniform(0.97, 1.03)
        bad = sum(random.random() < SCRAP_RATE for _ in range(self.cavities))
        sample = 1 if TEST_SAMPLE_EVERY and (self.job_cycles + 1) % TEST_SAMPLE_EVERY == 0 else 0

        self.machine_cycles += 1
        self.job_cycles += 1
        self.box_cycles += 1
        self.job_parts += self.cavities
        self.box_parts += self.cavities
        self.job_bad += bad
        self.box_bad += bad
        self.job_good += self.cavities - bad
        self.box_good += self.cavities - bad
        self.job_samples += sample
        self.box_samples += sample
        self.cycle_time_sum += cycle_time
        self.last_cycle_time = cycle_time

        await self.set_many({
            self.VALUES + "MachineCycleCounter": self.machine_cycles,
            self.VALUES + "JobCycleCounter": self.job_cycles,
            self.VALUES + "JobPartsCounter": self.job_parts,
            self.VALUES + "JobGoodPartsCounter": self.job_good,
            self.VALUES + "JobBadPartsCounter": self.job_bad,
            self.VALUES + "JobTestSamplesCounter": self.job_samples,
            self.VALUES + "BoxCycleCounter": self.box_cycles,
            self.VALUES + "BoxPartsCounter": self.box_parts,
            self.VALUES + "BoxGoodPartsCounter": self.box_good,
            self.VALUES + "BoxBadPartsCounter": self.box_bad,
            self.VALUES + "BoxTestSamplesCounter": self.box_samples,
            self.VALUES + "LastCycleTime": cycle_time,
            self.VALUES + "AverageCycleTime": self.cycle_time_sum / self.job_cycles,
            self.VALUES + "LastPartId": [f"{self.job}-{self.job_parts:06d}"],
        })

        finished = self.job_good >= JOB_PARTS
        event_time = datetime.now(timezone.utc)
        cycle_fields = dict(
            JobName=self.job,
            JobStatus=JOB_FINISHED if finished else JOB_IN_PRODUCTION,
            CurrentLotName=f"LOT-{self.job_number:04d}",
            PartId=f"{self.job}-{self.job_parts:06d}",
            CycleQuality=CQ_TEST_SAMPLE if sample else (CQ_BAD if bad else CQ_GOOD),
            CycleTime=cycle_time * 1000,
            AverageCycleTime=self.cycle_time_sum / self.job_cycles * 1000,
            MachineCycleCounter=self.machine_cycles,
            JobCycleCounter=self.job_cycles,
            JobPartsCounter=self.job_parts,
            JobGoodPartsCounter=self.job_good,
            JobBadPartsCounter=self.job_bad,
            JobTestSamplesCounter=self.job_samples,
            BoxId=f"{self.job}-B{self.box_number:03d}",
            BoxCycleCounter=self.box_cycles,
            BoxPartsCounter=self.box_parts,
            BoxGoodPartsCounter=self.box_good,
            BoxBadPartsCounter=self.box_bad,
            BoxTestSamplesCounter=self.box_samples,
        )
        message = f"cycle {self.job_cycles} of {self.job}"
        if LATE_EVENT_CHANCE and random.random() < LATE_EVENT_CHANCE:
            log.info("%s: holding back %s for %.0f s (late telemetry)", self.name, message, LATE_EVENT_DELAY)
            self.emit_late("CycleParametersEventType", message, 100, event_time, LATE_EVENT_DELAY, **cycle_fields)
        else:
            await self.emit("CycleParametersEventType", message, 100, time=event_time, **cycle_fields)

        if finished:
            self.state = "finished"
            log.info("%s: %s finished (%d good, %d bad)", self.name, self.job, self.job_good, self.job_bad)
            await self.set(self.VALUES + "JobStatus", JOB_FINISHED)
        elif self.box_parts >= BOX_PARTS:
            await self.new_box()


# ---- Multi-site demo: one machine per site, each site with its own tag naming rules -------------------------
# Site A reads IMM_01 through its EUROMAP 77 interface (the standard names, nothing extra here).
# Sites B and C expose IMM_02 / IMM_03 the way their local systems name things: a flat PLC tag list
# with vendor codes and milliseconds (B), a plant/shop/press hierarchy with text states and tenths of a
# second (C). All three map onto the same standard model in Intelligence Hub.
SITE_B_MODE = {MODE_AUTOMATIC: 1, MODE_MANUAL: 2, MODE_SETUP: 3}               # vendor codes, 0 = off
SITE_C_MODE = {MODE_AUTOMATIC: "Auto", MODE_MANUAL: "Hand", MODE_SETUP: "Changeover"}  # else "Idle"

SITE_VIEWS = {
    # machine number: (folder path under Objects, NodeId prefix, {tag: (type, value from the machine)})
    2: (["SiteB"], "SiteB.", {
        "L2_IMM02_State": (ua.VariantType.Int16, lambda m: SITE_B_MODE.get(m.mode, 0)),
        "L2_IMM02_Run": (ua.VariantType.Boolean, lambda m: m.production_status == PS_PRODUCTION),
        "L2_IMM02_CycTime_ms": (ua.VariantType.Int32, lambda m: round(m.last_cycle_time * 1000)),
        "L2_IMM02_AvgCycTime_ms": (ua.VariantType.Int32,
                                   lambda m: round(m.cycle_time_sum / m.job_cycles * 1000) if m.job_cycles else 0),
        "L2_IMM02_PartCnt": (ua.VariantType.Int32, lambda m: m.job_parts),
        "L2_IMM02_Job": (ua.VariantType.String, lambda m: m.job),
    }),
    3: (["SiteC", "Plant_C", "Molding_Shop", "Press_03"], "SiteC.Press_03.", {
        "State": (ua.VariantType.String, lambda m: SITE_C_MODE.get(m.mode, "Idle")),
        "InProduction": (ua.VariantType.Boolean, lambda m: m.production_status == PS_PRODUCTION),
        "CycleTime_ds": (ua.VariantType.Int32, lambda m: round(m.last_cycle_time * 10)),
        "AvgCycleTime_ds": (ua.VariantType.Int32,
                               lambda m: round(m.cycle_time_sum / m.job_cycles * 10) if m.job_cycles else 0),
        "PieceCount": (ua.VariantType.Int32, lambda m: m.job_parts),
        "WorkOrder": (ua.VariantType.String, lambda m: m.job),
    }),
}


class SiteView:
    """Variables mirroring one machine under a site's own naming rules (refreshed every tick)."""

    def __init__(self, machine: Machine, folders: list[str], prefix: str, tags: dict):
        self.machine, self.folders, self.prefix, self.tags = machine, folders, prefix, tags
        self.nodes: dict = {}

    async def create(self, server: Server, idx: int) -> None:
        parent, path = server.nodes.objects, ""
        for name in self.folders:
            path = f"{path}.{name}" if path else name
            parent = await parent.add_folder(ua.NodeId(path, idx), ua.QualifiedName(name, idx))
        for name, (vtype, _) in self.tags.items():
            initial = {ua.VariantType.String: "", ua.VariantType.Boolean: False}.get(vtype, 0)
            self.nodes[name] = await parent.add_variable(
                ua.NodeId(self.prefix + name, idx), ua.QualifiedName(name, idx), ua.Variant(initial, vtype))
        log.info("%s: site view %s (%s)", self.machine.name, "/".join(self.folders), ", ".join(self.tags))

    async def update(self) -> None:
        for name, (vtype, value) in self.tags.items():
            await self.nodes[name].write_value(ua.Variant(value(self.machine), vtype))


async def main() -> None:
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # asyncua is noisy about quirks in the published nodesets; only show its errors
    # unless debugging.
    logging.getLogger("asyncua").setLevel(logging.DEBUG if level == "DEBUG" else logging.ERROR)

    enable_index_range_reads()
    if os.getenv("TRACE_REQUESTS", "").lower() in ("1", "true", "yes"):
        enable_request_trace()
    server = Server()
    await server.init()
    server.set_endpoint(ENDPOINT)
    server.set_server_name("EUROMAP 77 Simulator")
    server.set_security_policy([ua.SecurityPolicyType.NoSecurity])

    for path in order_nodesets(NODESET_DIR):
        log.info("Importing %s", path.name)
        # strict_mode=False: skip (and log) individual bad nodes instead of aborting.
        # Published nodesets have quirks, e.g. GeneralTypes 1.02 defines two
        # EngineeringUnits children under the same parent (ns=1;i=6042 and i=6711).
        await server.import_xml(xmlstring=load_nodeset(path), strict_mode=False)

    if os.getenv("LEGACY_TYPE_DICTIONARIES", "0").lower() in ("1", "true", "yes"):
        await normalize_type_dictionaries(server)
    else:
        await remove_type_dictionaries(server)

    em77_idx = await server.get_namespace_index(EM77_URI)
    imm_type = await find_object_type(server, em77_idx, IMM_TYPE_NAME)
    if imm_type is None:
        raise SystemExit(f"{IMM_TYPE_NAME} not found in namespace {EM77_URI}")

    gt_idx = await server.get_namespace_index(GENERAL_TYPES_URI)
    event_types, server_gens, field_types = {}, {}, {}
    for name in EVENT_TYPES:
        etype = await find_object_type(server, gt_idx, name)
        if etype is None:
            log.warning("Event type %s not found; it won't be emitted", name)
            continue
        event_types[name] = etype
        field_types[name] = await event_field_types(etype)
        server_gens[name] = await server.get_event_generator(etype, server.nodes.server)
    log.info("Emitting events: %s", ", ".join(event_types))

    idx = await server.register_namespace(SIM_URI)
    machines = []
    for number in range(1, MACHINE_COUNT + 1):
        name = f"IMM_{number:02d}"
        obj = await server.nodes.objects.add_object(
            ua.NodeId(name, idx), ua.QualifiedName(name, idx), objecttype=imm_type.nodeid
        )
        machine = Machine(name, number)
        await machine.init_events(server, obj, event_types, server_gens, field_types)
        await machine.init(obj)
        machines.append(machine)

    views = []
    if os.getenv("SITE_VIEWS", "1").lower() in ("1", "true", "yes"):
        for machine in machines:
            if machine.number in SITE_VIEWS:
                view = SiteView(machine, *SITE_VIEWS[machine.number])
                await view.create(server, idx)
                await view.update()
                views.append(view)

    async with server:
        log.info("Serving %d machine(s) on %s", len(machines), ENDPOINT)
        while True:
            await asyncio.gather(*(m.tick() for m in machines))
            for view in views:
                await view.update()
            await asyncio.sleep(CYCLE_SECONDS)


if __name__ == "__main__":
    asyncio.run(main())
