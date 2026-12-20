"""`gigflow serve`: start the dashboard."""

from __future__ import annotations

import argparse

from ..config import ConfigError, load_settings
from . import auth, prepare
from .app import Dashboard, create_app


class ServeError(Exception):
    pass


def run(a: argparse.Namespace) -> int:
    import uvicorn

    s = load_settings()
    if s.job_search_root is None:
        raise ConfigError("No job search folder configured. Set GIGFLOW_SEARCH_ROOT or job_search_root.")
    if a.lan and a.host:
        raise ServeError("Give --lan or --host, not both.")
    try:
        host = a.host or (auth.lan_address() if a.lan else auth.LOOPBACK)
        auth.check_bind_address(host)
    except auth.AccessError as e:
        raise ServeError(str(e)) from None
    needs_token = a.require_token or not auth.is_loopback(host)
    token = auth.load_or_create_token(s.data_dir) if needs_token else None  # data_dir exists: db_path needs it
    dash = Dashboard(root=s.job_search_root, db_path=s.db_path, token=token, jobs_dir=a.jobs_dir, data_dir=s.data_dir,
                     preparer=prepare.make_preparer(s))
    app = create_app(dash, allowed_hosts=auth.allowed_hosts(host))
    base = f"http://{host}:{a.port}"
    print(f"Dashboard on {base}")
    if token:
        print(f"Open this address once on the phone (it is private, keep it to yourself):\n  {base}/?token={token}")
        print("The page then keeps the token in a cookie. Stop the server with Ctrl+C.")
    else:
        print("This PC only. Stop the server with Ctrl+C.")
    # no access log: the request lines would carry the token and the job ids
    uvicorn.run(app, host=host, port=a.port, log_level="warning", access_log=False)
    return 0
