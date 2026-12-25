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
| Wipe Client Paint | Yes   | Yes       | No        | No     |
+-------------------+-------+-----------+-----------+--------+
| Stage / Slides    | Yes   | No        | Yes       | No     |
+-------------------+-------+-----------+-----------+--------+
| Speaker Notes     | Yes   | No        | Yes       | No     |
+-------------------+-------+-----------+-----------+--------+
| Q&A Submit/Vote   | Yes   | Yes       | Yes       | Yes    |
+-------------------+-------+-----------+-----------+--------+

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
