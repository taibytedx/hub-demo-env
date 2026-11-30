# Nodesets

Put the companion-spec NodeSet2 XML files in this folder. They are copied into the
image at build time. The order doesn't matter: the server reads each file's
`<Model ModelUri>` / `<RequiredModel>` entries, sorts them by dependency, and stops
with a clear error if one is missing.

EUROMAP 77 v1.01 (IMM2MES) requires DI 1.02+ and PlasticsRubber GeneralTypes 1.02
(EUROMAP 83). Download from https://github.com/OPCFoundation/UA-Nodeset (branch `latest`):

| File | Repo path |
|---|---|
| `Opc.Ua.Di.NodeSet2.xml` | `DI/Opc.Ua.Di.NodeSet2.xml` |
| `Opc.Ua.PlasticsRubber.GeneralTypes.NodeSet2.xml` | `PlasticsRubber/GeneralTypes/1.02/Opc.Ua.PlasticsRubber.GeneralTypes.NodeSet2.xml` |
| `Opc.Ua.PlasticsRubber.IMM2MES.NodeSet2.xml` | `PlasticsRubber/IMM2MES/1.01/Opc.Ua.PlasticsRubber.IMM2MES.NodeSet2.xml` |

PowerShell, from this folder:

```powershell
$base = "https://raw.githubusercontent.com/OPCFoundation/UA-Nodeset/latest"
"DI/Opc.Ua.Di.NodeSet2.xml",
"PlasticsRubber/GeneralTypes/1.02/Opc.Ua.PlasticsRubber.GeneralTypes.NodeSet2.xml",
"PlasticsRubber/IMM2MES/1.01/Opc.Ua.PlasticsRubber.IMM2MES.NodeSet2.xml" | ForEach-Object {
  Invoke-WebRequest "$base/$_" -OutFile (Split-Path $_ -Leaf)
}
```

Then rebuild: `docker compose up -d --build`.
