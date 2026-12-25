import argparse
from datetime import date

import uvicorn

from qc.app import configure, create_app, refresh
from qc.sync import yesterday


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("command", choices=["serve", "sync"], nargs="?", default="serve")
    args.add_argument("--date", type=date.fromisoformat)
    opts = args.parse_args()
    env, runtime, sessions = configure()
    if opts.command == "sync":
        result = refresh(env, runtime, sessions, opts.date or yesterday())
        print(result)
        raise SystemExit(0 if all(v == "ok" for v in result.values()) else 1)
    uvicorn.run(create_app(sessions, env=env, runtime=runtime),
                host=env.get("QC_HOST") or "127.0.0.1", port=int(env.get("QC_PORT") or 18721))
