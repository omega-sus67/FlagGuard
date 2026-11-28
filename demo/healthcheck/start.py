"""Start the pinned app with the FlagGuard client SDK key."""

import os
import sys


def main():
    checkout, port = sys.argv[1:]
    os.chdir(checkout)
    os.environ["NEXT_PUBLIC_FLAGSMITH_ENVIRONMENT_ID"] = os.environ[
        "FLAGSMITH_ENVIRONMENT_KEY"
    ]
    next_bin = "node_modules/.bin/next"
    os.execv(next_bin, [next_bin, "dev", "--hostname", "127.0.0.1", "--port", port])


if __name__ == "__main__":
    main()
