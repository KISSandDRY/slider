Architecture Overview
=====================

Slider follows a **single-source-of-truth** backend architecture: all authorization, RBAC,
session security, input dispatch, deck sync, annotations, Q&A, rehearsal pacing, and report
generation live in shared Python domain services composed by :class:`slider.state.ServerState`.

Presentation Surfaces
---------------------

* **CLI** (``slider.cli``, ``slider.cli_args``, ``slider.cli_doctor``, ``slider.ctl``) — server lifecycle, diagnostics, daemon control, config linting/migration.
* **Interactive TUI** (``slider.tui``, ``slider.tui_views``, ``slider.tui_source``) — adaptive terminal console for QR/URL, real-time searchable logs, clients, and mode-contextual controls.
* **PySide6 Desktop GUI** (``slider.gui_qt``, ``slider.qt_gui``) — optional Qt 6 desktop GUI (Simple/Advanced UI layout profiles, split Stage workspace, 7 locales + RTL) and consolidated native Qt tray (auto-launched when started outside a terminal unless ``--no-gui``).
* **Local Automation & Webhooks** (``slider.local_api``, ``slider.webhooks``) — strict HMAC-SHA256 loopback REST endpoints (``/api/v1/local/*``) and non-blocking signed outgoing webhooks.
* **Web UI** (``src/slider/web/``) — responsive ES module frontend consuming REST, SSE, and WebSocket APIs (Presentation, Desktop Remote, Media Deck, Nav Joystick, Slide Paint, and Admin Console).

Core Backend Modules
--------------------

.. automodule:: slider.audio_control
   :members: HostAudioController, HostAudioStatus, classify_sink_type
   :no-index:

.. automodule:: slider.config
   :members: RemoteConfig, ActionConfig, ModeDefinition, build_config, load_config_file
   :no-index:

.. automodule:: slider.join_security
   :members: JoinSecurityManager, ShortLivedInvite, PinRateLimitError, InviteTokenError
   :no-index:

.. automodule:: slider.mac_oui
   :members: lookup_mac_vendor, is_randomized_mac
   :no-index:

.. automodule:: slider.reports
   :members: ModerationAuditLog, build_session_report, export_report_markdown, export_report_json, export_report_csv
   :no-index:

.. automodule:: slider.retention
   :members: RetentionPolicy, RetentionManager, purge_all_local_traces
   :no-index:

.. automodule:: slider.tls
   :members: TlsConfig, prepare_tls_config, has_cryptography_backend, format_windows_trust_instructions
   :no-index:

.. automodule:: slider.webhooks
   :members: WEBHOOK_EVENTS, WebhookSubscription, WebhookDispatcher, sign_payload, sign_http_request, verify_http_signature, verify_webhook_signature
   :no-index:
