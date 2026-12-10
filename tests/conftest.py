"""Test setup that must run before the app is imported.

The server refuses to start without TRAJMAP_SECRET_KEY. Tests set a stand-in
here so create_app stays free of any pytest check. This value is not a
server secret.
"""

import os

os.environ.setdefault("TRAJMAP_SECRET_KEY", "test-only-secret-key-not-for-the-server")
