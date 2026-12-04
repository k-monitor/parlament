"""The ways out to Facebook a run crawls through: one, or — logged out — several
at once.

Logged out, a run is paced by Facebook's login wall, which is keyed by IP: one
address loads at most ``--loads-per-hour`` (60) things an hour, so a pass over
~200 pages takes about a day. Each extra exit is another IP with a cap of its
own: two exits, half the time.

The first exit is the route a run has always taken — the SSH tunnel of
``PARLAMONITOR_SSH_HOST``, or else the direct connection (``FBARCHIVE_PROXY`` if
set). ``FBARCHIVE_EXTRA_SSH_HOSTS`` adds more SSH hosts, each entry
``[user@]host[:port][=keyfile]``, separated by commas or whitespace; the user, the
port (22), the key, its passphrase and ``known_hosts`` default to the
``PARLAMONITOR_SSH_*`` ones. Each exit gets a browser of its own, with its own
logged-out profile (the first keeps ``browser-profile-anon``), its own load pacer
and its own login-wall state; the pages go to whichever exit is free next
(``runner.run_once``).

Logged in, a run only ever uses the first exit: the account's session must keep
one IP.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
from pathlib import Path

from .config import BrowserConfig, Paths

logger = logging.getLogger(__name__)

_SPLIT = re.compile(r"[\s,]+")
_ENTRY = re.compile(r"^(?:(?P<user>[^@\s=]+)@)?(?P<host>[^@:\s=]+)(?::(?P<port>\d{1,5}))?"
                    r"(?:=(?P<key>\S+))?$")


@dataclass(frozen=True)
class SSHHost:
    host: str
    port: int
    user: str | None
    key: str | None

    @property
    def name(self) -> str:
        return f"{self.host}:{self.port}"


@dataclass(frozen=True)
class Exit:
    name: str               # "host:port", or "direct" / "proxy"
    cfg: BrowserConfig      # what egress() and the browser get for it
    anon_profile: Path      # its own logged-out browser profile


def parse_hosts(text: str | None, *, user: str | None = None, key: str | None = None,
                port: int = 22) -> list[SSHHost]:
    """``FBARCHIVE_EXTRA_SSH_HOSTS`` → hosts, filling in the defaults. Raises
    ``ValueError`` for an entry it cannot read."""
    out = []
    for entry in _SPLIT.split((text or "").strip()):
        if not entry:
            continue
        m = _ENTRY.match(entry)
        if not m or (m["port"] and not 0 < int(m["port"]) < 65536):
            raise ValueError(f"FBARCHIVE_EXTRA_SSH_HOSTS: cannot read {entry!r} "
                             f"(use [user@]host[:port][=keyfile])")
        out.append(SSHHost(host=m["host"], port=int(m["port"] or port),
                           user=m["user"] or user, key=m["key"] or key))
    return out


def _slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9.-]+", "_", name)


def plan(cfg: BrowserConfig, paths: Paths, *, logged_in: bool) -> list[Exit]:
    """The exits of one run, the main route first."""
    if cfg.ssh_host:
        first = Exit(f"{cfg.ssh_host}:{cfg.ssh_port}", cfg, paths.anon_profile)
    else:
        first = Exit("proxy" if cfg.proxy else "direct", cfg, paths.anon_profile)
    exits = [first]
    if not cfg.ssh_extra:
        return exits
    if logged_in:
        logger.info("FBARCHIVE_EXTRA_SSH_HOSTS is not used logged in: the account's session "
                    "keeps one IP (%s)", first.name)
        return exits
    seen = {first.name}
    for h in parse_hosts(cfg.ssh_extra, user=cfg.ssh_user, key=cfg.ssh_key, port=cfg.ssh_port):
        if h.name in seen:
            logger.warning("FBARCHIVE_EXTRA_SSH_HOSTS: %s is listed twice; one browser goes "
                           "through it", h.name)
            continue
        seen.add(h.name)
        # egress() tells a missing user or key apart, and fails this exit only
        exits.append(Exit(h.name, replace(cfg, ssh_host=h.host, ssh_port=h.port,
                                          ssh_user=h.user, ssh_key=h.key, ssh_extra=None),
                          paths.anon_profile_for(_slug(h.name))))
    return exits
