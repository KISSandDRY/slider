Configuration Files (TOML / JSON)
==================================

Slider supports portable ``.toml`` and ``.json`` configuration presets (Schema **v2**) loaded via
``slider -c path/to/remote.toml``. CLI flags always override values loaded from a config file.

Validate & Migrate Presets
--------------------------

.. code-block:: bash

   # Inspect effective config, lint for warnings, or migrate legacy v1 keys
   slider config show
   slider config lint remote.toml
   slider config migrate remote.toml

Annotated ``remote.toml`` Example
---------------------------------

.. code-block:: toml

   schema_version = 2

   # Network & TLS
   host = "0.0.0.0"
   port = 41458
   # random_port = true           # Mutually exclusive with explicit port
   tls = true
   # tls_cert = "/path/cert.pem"
   # tls_key = "/path/key.pem"
   trusted_proxies = []           # Reverse-proxy IPs allowed to send X-Forwarded-*
   enable_mdns = false            # Opt-in RFC 6762 (.local) LAN discovery
   mdns_name = "slider"
   webhooks = []                  # Outgoing HTTP/HTTPS webhook targets for Stream Deck / OBS / HA
   # webhook_secret = "change-me" # Shared HMAC-SHA256 secret for /api/v1/local/* & webhooks

   # Mode, Presentation & Display
   mode = "presentation"          # presentation | remote | media | navigation | simple
   title = "Conference Talk"
   auto_title_mode = "off"        # off | deck | slide | auto (dynamic browser tab title)
   target_monitor = "auto"        # auto | primary | monitor name/index
   jump_mode = "digits_enter"     # digits_enter | relative_steps
   enable_preview = true
   enable_overlay = true
   rehearsal_mode = true
   target_minutes = 15.0

   # Access Control, Roles & Moderation
   lock_ip = false
   admin_mode = "first"           # first | password
   # admin_password = "change-me"
   join_pin = "482910"            # 4-8 alphanumeric; gates ALL clients including first-join Admin
   join_policy = "viewer"         # allow | viewer | muted | reject
   auto_viewer_on_connect = true
   max_clients = 30
   client_paint_enabled = false
   clipboard_enabled = false      # Admin-only even when enabled
   qa_enabled = true
   qa_moderation = true
   use_trust_store = true

   # Auto-Purge & Zero-Trace Public-PC Privacy
   purge_on_exit = false
   zero_trace = false

   # Optional custom action buttons (overrides built-in mode buttons when present)
   # swipe_left_action = "next"
   # swipe_right_action = "prev"
   # [[actions]]
   # id = "next"
   # label = "Next"
   # icon = "▶"
   # keys = ["right"]
   # color = "#2e7d32"
   # size = "large"

Supported Key Aliases & Deprecations
------------------------------------

* ``profile`` → ``mode`` (deprecated warning; run ``slider config migrate``)
* ``ip_lock`` → ``lock_ip``
* ``admin_pass`` → ``admin_password``
* ``mdns`` → ``enable_mdns``
* ``preview_enabled`` / ``overlay_enabled`` / ``rehearsal_enabled`` / ``trust_store_enabled`` / ``trusted_devices_path`` are accepted transparently as aliases for ``enable_preview`` / ``enable_overlay`` / ``rehearsal_mode`` / ``use_trust_store`` / ``trust_store_path``.
* ``total_slides``, ``retention_minutes``, ``scroll_mode``, ``ephemeral``, and ``auto_start_ydotoold`` emit non-fatal deprecation warnings (``ephemeral`` maps to ``zero_trace``, ``auto_start_ydotoold`` maps to ``auto_start_daemon``).
