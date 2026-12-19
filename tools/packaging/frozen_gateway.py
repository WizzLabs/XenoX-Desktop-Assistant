"""Dispatch only the bundled local gateway, never arbitrary Python modules."""
import os
import sys

if sys.argv[1:] == ["-m", "gateway.app"]:
    if not os.environ.get("XENOX_GATEWAY_ADMIN_TOKEN", "").strip():
        raise SystemExit(2)
    import uvicorn
    from gateway.app import create_app

    uvicorn.run(create_app(), host="127.0.0.1", port=8765, proxy_headers=True, log_config=None)
    raise SystemExit(0)
