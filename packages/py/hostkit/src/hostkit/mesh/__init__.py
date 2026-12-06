"""dock mesh: paired machines on a LAN lend model servers to each other.

  identity   this machine's Ed25519 key and self-signed cert, and its fingerprint
  peers      the paired machines (<home>/mesh/peers.json)
  wire       the length-prefixed JSON header and the protocol number
  tlsctx     TLS 1.3 contexts and the fingerprint pin
  pair       the one-time pairing (SPAKE2 over a 6-digit code)
  discovery  mDNS announce and browse (optional: --address works without it)
"""
