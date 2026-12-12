## Your AnkusDrive server

You have your own AnkusDrive MCP server (FreeCAD 1.1 + CalculiX behind it). You
reach it from your shell through the bridge script; nothing else shares it.

    B="python {BRIDGE}"; R={RUN}
    $B tools $R                          # one line per tool (287 tools)
    $B tools $R pad pocket               # full schemas for the tools you need
    $B call  $R new_document '{"name": "x"}'

Every call is one MCP tool call and is logged. You may also write a short Python
script that imports `call` from {BRIDGE} (`sys.path.insert(0, "{BRIDGE_DIR}")`,
`from bridge import call`, `call(RUN, tool, args)` returns `{n, tool, is_error,
result, images}`) to send a batch of calls; it goes through the same server.

Rules: build only with AnkusDrive tools through this bridge (run_script is off;
do not import FreeCAD yourself). Write files only under {WORK}. Use plain
absolute paths for every file you save.

Known AnkusDrive bugs to avoid: a `pocket` after `partdesign_fillet` on the same
body fails, so cut holes and pockets before any fillet (or skip cosmetic fillets).
