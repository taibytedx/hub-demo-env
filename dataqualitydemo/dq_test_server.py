"""
OPC UA test server that injects data quality faults on demand.

Each tag exercises one check: quality, format, range, rate of change,
frozen, gap and duplicate. Faults run on a repeating cycle so you can
watch your pipeline catch them.

Requires: pip install asyncua
Run:      python dq_test_server.py
Endpoint: opc.tcp://0.0.0.0:4840/dqtest/   (no security, for testing only)
"""

import asyncio
import math
import random
from datetime import datetime, timezone

from asyncua import Server, ua
from asyncua.ua import StatusCodes

ENDPOINT = "opc.tcp://0.0.0.0:4840/dqtest/"
UPDATE_SECONDS = 1.0     # normal update interval
CYCLE_SECONDS = 120      # length of one fault cycle


def now():
    return datetime.now(timezone.utc)


def dv(value, status=StatusCodes.Good, ts=None, vtype=ua.VariantType.Double):
    """Build a DataValue with an explicit status code and source timestamp."""
    ts = ts or now()
    return ua.DataValue(
        ua.Variant(value, vtype),
        ua.StatusCode(status),
        SourceTimestamp=ts,
        ServerTimestamp=now(),
    )


def baseline(t):
    """Normal process signal: slow sine plus a little noise, about 40-60."""
    return 50 + 10 * math.sin(t / 20) + random.uniform(-0.2, 0.2)


async def main():
    server = Server()
    await server.init()
    server.set_endpoint(ENDPOINT)
    server.set_server_name("DQ Test Server")
    server.set_security_policy([ua.SecurityPolicyType.NoSecurity])

    idx = await server.register_namespace("urn:dqtest")
    folder = await server.nodes.objects.add_folder(idx, "DQTest")

    names = ["Quality", "Format", "Range", "RateOfChange",
             "Frozen", "Gap", "Duplicate", "Normal"]
    tags = {}
    for name in names:
        node = await folder.add_variable(idx, name, 0.0)
        tags[name] = node

    print(f"DQ test server running at {ENDPOINT}")
    for n, node in tags.items():
        print(f"  Objects/DQTest/{n:<13} NodeId: {node.nodeid.to_string()}")

    # The quality tag steps through these, 15 s each.
    quality_steps = [
        StatusCodes.Good,
        StatusCodes.UncertainLastUsableValue,
        StatusCodes.BadSensorFailure,
        StatusCodes.BadCommunicationError,
    ]

    start = now()
    frozen_value = None
    duplicate_dv = None

    async with server:
        while True:
            t = (now() - start).total_seconds()
            phase = t % CYCLE_SECONDS     # position in the fault cycle
            v = baseline(t)

            # Normal: control signal with no faults.
            await tags["Normal"].write_value(dv(v))

            # Quality: Good -> Uncertain -> Bad (sensor) -> Bad (comms), 15 s each.
            status = quality_steps[int(phase // 15) % len(quality_steps)]
            await tags["Quality"].write_value(dv(v, status))

            # Format: NaN at 20 s, +Infinity at 40 s, sentinel -9999 at 60 s.
            fmt = v
            if 20 <= phase < 22:
                fmt = float("nan")
            elif 40 <= phase < 42:
                fmt = float("inf")
            elif 60 <= phase < 62:
                fmt = -9999.0
            await tags["Format"].write_value(dv(fmt))

            # Range: above a 0-100 limit from 30-35 s, below it from 90-95 s.
            rng = v
            if 30 <= phase < 35:
                rng = 150.0 + random.uniform(-1, 1)
            elif 90 <= phase < 95:
                rng = -20.0 + random.uniform(-1, 1)
            await tags["Range"].write_value(dv(rng))

            # Rate of change: one-sample spike at 25 s; steep ramp 70-80 s.
            roc = v
            if 25 <= phase < 26:
                roc = v + 80
            elif 70 <= phase < 80:
                roc = v + (phase - 70) * 8   # 8 units per second
            await tags["RateOfChange"].write_value(dv(roc))

            # Frozen: same value, advancing timestamps, from 45-75 s.
            if 45 <= phase < 75:
                if frozen_value is None:
                    frozen_value = v
                await tags["Frozen"].write_value(dv(frozen_value))
            else:
                frozen_value = None
                await tags["Frozen"].write_value(dv(v))

            # Gap: no updates at all from 50-80 s.
            if not (50 <= phase < 80):
                await tags["Gap"].write_value(dv(v))

            # Duplicate: from 100-110 s, rewrite the identical value and
            # source timestamp every cycle.
            if 100 <= phase < 110:
                if duplicate_dv is None:
                    duplicate_dv = (v, now())
                val, ts = duplicate_dv
                await tags["Duplicate"].write_value(dv(val, ts=ts))
            else:
                duplicate_dv = None
                await tags["Duplicate"].write_value(dv(v))

            await asyncio.sleep(UPDATE_SECONDS)


if __name__ == "__main__":
    asyncio.run(main())