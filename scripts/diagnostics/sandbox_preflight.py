"""Compatibility entry point for the sandbox preflight diagnostic.

The implementation lives in software_factory so it is available after the
project is installed as a package, not only from a repository checkout.
"""

from software_factory.sandbox_preflight import (
    PROBES,
    TIMEOUT_SECONDS,
    _run_probe,
    build_preflight,
    main,
    json,
    os,
    platform,
    shutil,
    subprocess,
)

if __name__ == "__main__":
    raise SystemExit(main())
