HTTP, SSE & WebSocket Protocol
==============================

All authenticated endpoints live under ``/<token>/`` and compare tokens in constant time
(``secrets.compare_digest``).

Protocol Versioning
-------------------

* Current wire protocol version: ``protocol_version = 2``.
* Emitted on ``GET /<token>/api/config``, ``GET /<token>/api/ping``, ``GET /<token>/api/state``,
  ongoing SSE ``state`` frames (``GET /<token>/api/events``), and WebSocket ``pong`` responses.
* Browser clients detecting a mismatched ``protocol_version`` display a brief toast and perform a
  loop-guarded reload to fetch updated static assets.

Role-Based Access Control (RBAC)
--------------------------------

+-------------------+-------+-----------+-----------+--------+
| Capability        | Admin | Moderator | Presenter | Viewer |
+===================+=======+===========+===========+========+
| Manage Server     | Yes   | No        | No        | No     |
+-------------------+-------+-----------+-----------+--------+
| Monitor Selector  | Yes   | No        | No        | No     |
+-------------------+-------+-----------+-----------+--------+
| Host Clipboard    | Yes   | No        | No        | No     |
+-------------------+-------+-----------+-----------+--------+
| Moderate Q&A      | Yes   | Yes       | No        | No     |
+-------------------+-------+-----------+-----------+--------+
| Wipe Client Paint | Yes   | No        | No        | No     |
+-------------------+-------+-----------+-----------+--------+
| Stage / Slides    | Yes   | No        | Yes       | No     |
+-------------------+-------+-----------+-----------+--------+
| Speaker Notes     | Yes   | No        | Yes       | No     |
+-------------------+-------+-----------+-----------+--------+
| Q&A Submit/Vote   | Yes   | Yes       | Yes       | Yes    |
+-------------------+-------+-----------+-----------+--------+

* ``GET /<token>/api/tls/ca.crt`` — opt-in download of Slider's persistent Local LAN CA public certificate (when local CA TLS is active and ``--zero-trace`` is off).
* ``GET /<token>/api/media/audio`` & ``POST /<token>/api/media/audio`` — query and adjust host playback volume, mute state, and active output sink icon (``headphones`` / ``speakers`` / ``hdmi``) for the Media Deck slider and Remote inline media bar.
* ``POST /<token>/api/qa/delete`` — allows any connected client to delete a Live Q&A question they authored (matched via server-bound client identity cookie).
* ``GET /<token>/api/preview?tier=low|med|high`` — adaptive per-client preview tiers selected automatically from viewport size, DPR, and zoom level (plus admin-configurable Live Preview Quality override).
* Host callers (local CLI, TUI, Qt GUI, loopback Web Admin) hold **host supremacy** and can mute, kick, ban, demote, or block drawing on any remote client, including the active remote Admin. Muted clients receive ``423`` on Q&A submissions, upvotes, and reactions.

PIN Gating & First-Join Admin
-----------------------------

When a Join PIN is enabled (``--join-pin`` / ``--require-pin``), **every** non-host client must
pass ``POST /<token>/api/pin/verify`` (protected by per-IP exponential backoff) **before** being
admitted, claiming ``lock_ip``, or receiving ``admin_mode = "first"`` Admin privileges.

Binary Preview Framing (``PSF2``)
---------------------------------

Remote mode streams dirty-tile JPEG deltas over WebSocket binary frames (magic ``PSF2``):
12-byte big-endian header ``(!4sBHHHB)`` followed by ``rect_count`` rectangles ``(!HHHHI)`` plus
compressed tile payloads. New joins and clients recovering from dropped frames automatically receive
a full keyframe.

Signed Local REST, Webhook & Plugin API (``/api/v1/local/*``)
-------------------------------------------------------------

For local automation tools (**Stream Deck**, **Home Assistant**, **OBS**, or shell scripts),
Slider exposes strict HMAC-SHA256 authenticated endpoints restricted exclusively to loopback
(``127.0.0.1`` / ``::1``).

Authentication (Strict HMAC-SHA256 Only)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Every request to ``/<token>/api/v1/local/*`` must come from loopback and include:

* ``X-Slider-Timestamp``: current Unix epoch seconds (validated within a ``±60s`` replay window).
* ``X-Slider-Signature``: ``sha256=<hex>`` computed via HMAC-SHA256 using ``--webhook-secret``
  (or the session ``ctl_secret`` if omitted) over::

    <timestamp>.<METHOD>.<raw_path>.<raw_body_bytes>

Endpoints
~~~~~~~~~

* ``GET /<token>/api/v1/local/status`` — returns current mode, slide, deck name, black-screen flag,
  online clients, Q&A counters, rehearsal state, uptime, and webhook delivery counters.
* ``POST /<token>/api/v1/local/action`` — dispatches local commands:
  ``{"action": "next" | "prev" | "black_screen" | "jump" | "mode" | "rehearsal" | "clear_ink" | "mute_all"}``.
* ``GET /<token>/api/v1/local/webhooks`` — lists registered outgoing webhook subscriptions and stats.
* ``POST /<token>/api/v1/local/webhooks`` — registers a subscription
  (``{"url": "http://127.0.0.1:8123/api/webhook/slider", "events": ["on_slide_change"], "label": "OBS"}``)
  or dispatches a signed connectivity ping (``{"action": "test"}``).
* ``DELETE /<token>/api/v1/local/webhooks/<id>`` — removes a webhook subscription live.

Outgoing Webhook Events
~~~~~~~~~~~~~~~~~~~~~~~

Configure targets via ``--webhook URL`` (repeatable), ``webhooks = [...]`` in TOML, or
``POST /<token>/api/v1/local/webhooks``. Every delivery is signed over ``<timestamp>.<body>``
in ``X-Slider-Signature: sha256=<hex>`` alongside ``X-Slider-Event``, ``X-Slider-Delivery``,
and ``X-Slider-Timestamp``.

Supported events: ``on_slide_change``, ``on_qa_approved``, ``on_black_screen``,
``on_mode_change``, ``on_client_join``, ``on_client_leave``, and ``on_rehearsal_overtime``.
