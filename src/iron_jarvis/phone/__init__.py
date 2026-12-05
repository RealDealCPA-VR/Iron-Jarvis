"""Your phone (next leaps 11-a): a paired phone opens the real app over Tailscale.

* ``models``: the ``phonedevice`` table (one row per paired phone, the key's
  hash only).
* ``devices``: the store of paired phones and their open sockets, one lock.
* ``context``: which phone the request being served came from.
* ``allowed``: what the phone may not do, in words, and the route census.
* ``network``: this PC's Tailscale addresses, and the allowed network.
* ``door``: the phone's own door, a second server inside the daemon, on
  ``phone_port`` (8789), only while ``phone_access`` is on.
"""
