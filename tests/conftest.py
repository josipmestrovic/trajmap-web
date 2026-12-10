"""Test setup that must run before the app is imported.

The server refuses to start without TRAJMAP_SECRET_KEY. Tests set a stand-in
here so create_app stays free of any pytest check. This value is not a
server secret.
"""

import os

# A server start rejects a key shorter than 32 characters. Replace a missing
# or too-short value so a leftover from an older check does not fail the suite.
_TEST_SECRET_KEY = "test-only-secret-key-not-for-the-server"
if len(os.environ.get("TRAJMAP_SECRET_KEY", "").strip()) < 32:
    os.environ["TRAJMAP_SECRET_KEY"] = _TEST_SECRET_KEY
