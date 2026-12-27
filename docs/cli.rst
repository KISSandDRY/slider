CLI Reference & Packaging
=========================

Common Commands
---------------

.. code-block:: bash

   slider --mode presentation --require-pin
   slider --mode remote --no-ip-lock --join-policy viewer
   slider --no-tls --no-auto-daemon
   slider --gui -d
   slider --mdns --mdns-name lecture-hall
   slider --webhook http://127.0.0.1:8123/api/webhook/slider --webhook-secret my-hmac-key
   slider -c workshop.toml --monitor DP-1
   slider --doctor --json
   slider debug-bundle -o slider-debug.zip
   slider config show
   slider config lint workshop.toml
   slider config migrate workshop.toml
   slider completions install
   slider purge-traces

Dependencies & Optional Extras
------------------------------

Slider uses a pragmatic dependency model declared in ``pyproject.toml`` (no runtime auto-downloads):

* **Windows runtime defaults:** ``cryptography>=44.0.1`` (in-process persistent Local LAN CA TLS without ``openssl.exe``) and ``pillow>=11.0`` (fast image/thumbnail handling).
* **Optional extras:**
  * ``slider[gui]`` — PySide6 (Qt 6) Desktop Control GUI & consolidated native Qt System Tray
  * ``slider[tls]`` — ``cryptography`` in-process TLS on POSIX hosts without ``openssl``
  * ``slider[preview]`` — ``pillow`` fast JPEG/PSF2 dirty-tile encoding
  * ``slider[qr]`` — ``qrcode`` library (built-in ISO 18004 encoder is used otherwise)
* **Developer & docs groups:** ``dev`` (``ruff``, ``mypy``, ``pytest``, ``coverage``), ``build`` (``pyinstaller``), and ``docs`` (``sphinx``).

Console-Close Cleanup
---------------------

When closed abruptly (clicking a terminal window's ``X`` button), Slider installs a Win32
``SetConsoleCtrlHandler`` handler (``CTRL_CLOSE_EVENT`` / ``CTRL_LOGOFF_EVENT`` /
``CTRL_SHUTDOWN_EVENT``) on Windows and ``SIGTERM``/``SIGHUP`` handlers on POSIX, executing a
single idempotent teardown of sockets, overlays, child helpers, temporary certs, and firewall rules.
