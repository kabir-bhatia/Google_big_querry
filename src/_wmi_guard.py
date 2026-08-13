"""
Windows WMI guard. IMPORT THIS BEFORE ANY THIRD-PARTY PACKAGE.

WHY THIS EXISTS
---------------
On some Windows hosts the WMI service stops responding. Python's
platform.win32_ver() queries WMI as its canonical source, so ANY call to
platform.system() / platform.machine() / platform.uname() blocks forever.

That is not a rare code path. Observed hangs on this machine:

    pip      -> vendored truststore -> platform.system()
    scipy    -> scipy.sparse -> numpy.testing -> platform.machine()
    gcloud   -> (subprocess spawned by google.auth) -> platform.system()

Because the trigger sits inside third-party *module bodies*, the guard only
works if it runs before those imports. Import order matters here, which is why
this is a standalone module rather than a few lines inside bq_client.

HOW IT WORKS
------------
platform._wmi_query() raises OSError("not supported") when the module global
`_wmi` is falsy, and platform._win32_ver() catches exactly that and falls back
to sys.getwindowsversion(). Clearing the global therefore follows the standard
library's own documented degradation path -- no monkeypatching of behaviour,
no wrong values, and a no-op cost on a healthy machine.

The only thing given up is the WMI-sourced service-pack string, which nothing
in this project reads.
"""

import sys

if sys.platform == "win32":
    import platform

    platform._wmi = None
