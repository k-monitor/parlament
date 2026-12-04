# SSH exit

A container that runs sshd for one purpose: to let the archiver's key open TCP
connections to web ports on the internet, so that they leave from this machine's
IP. It is the server side of `PARLAMONITOR_SSH_HOST` and of each entry of
`FBARCHIVE_EXTRA_SSH_HOSTS` (see [Several exits at once](../README.md#several-exits-at-once-logged-out)):
one of these on each machine with an IP of its own gives the logged-out crawl
one more exit, with a load cap of its own. Parlamonitor's sync tunnel
(`scraper/parlamonitor/ssh_proxy.py`) can use it too.

A key in `authorized_keys` can do this and nothing else:

| | |
| --- | --- |
| forward to any internet host on port 443 or 80 (`PERMIT_OPEN`) | yes |
| forward to another port | refused by sshd ("administratively prohibited") |
| forward to loopback, private, link-local, CGNAT or multicast addresses, or to the networks this machine is on (the router, the NAS, the IPv6 LAN prefix) | refused by an nftables rule in the container (`BLOCK_LAN`); only the container's DNS servers, on port 53, are let through |
| shell, command, sftp, pty | refused: `MaxSessions 0`, a `ForceCommand`, a `nologin` shell and `restrict` on every key |
| remote (`-R`) or socket forwarding, agent, X11, tun | off |
| any user but `socks`, a password, root | refused: one account, keys only |

What it cannot stop: whoever holds an authorized key can reach any website from
this machine's IP. Authorize only the archiver's key.

sshd runs in a read-only container with SETUID, SETGID and SYS_CHROOT only (for
its privilege separation). The entrypoint also gets NET_ADMIN, inside the
container's own network namespace, to set up the firewall, and drops it before
it starts sshd.

## Set up a machine

It needs podman (4.4 or later, for the pasta network) and podman-compose, rootless
or not.

```bash
# on your machine: copy this directory over
scp -r fbarchive/ssh-exit me@box1.example.org:

# on box1
cd ssh-exit
cp .env.example .env              # SSH_PORT: the port the archiver will connect to
cat > authorized_keys             # paste the archiver's public key, then Ctrl-D
./build.sh                        # the image: localhost/ssh-exit:latest
podman-compose up -d
podman-compose logs               # host key fingerprint and its known_hosts line
```

`build.sh` makes the image without `podman build`: it runs `setup.sh` in a stock
Alpine container and commits the result. Since buildah 1.44 (podman 6), `podman
build` first mounts an overlay over the build context directory, and on hosts
where the kernel refuses that mount every build fails before its first step
(`mounting an overlay over build context directory: ... operation not
permitted`); there is no switch to turn it off. Where `podman build` works,
`podman-compose up -d --build` makes the same image from the `Containerfile`.

The archiver's public key is the `.pub` of its `PARLAMONITOR_SSH_KEY_FILE`;
`ssh-keygen -y -f /path/to/tunnel_key` prints it if you only have the private key.
Authorize the same key on every exit, so `FBARCHIVE_EXTRA_SSH_HOSTS` entries need
no `=keyfile`.

Then make the port reachable: forward `SSH_PORT` on the router if the machine is
behind one, and open it in the host firewall (`firewall-cmd --add-port=2222/tcp
--permanent && firewall-cmd --reload`, or `ufw allow 2222/tcp`).

To bring it back after a reboot, `restart: always` needs podman's restart unit:

```bash
# rootless
loginctl enable-linger "$USER"
systemctl --user enable podman-restart.service
# rootful (sudo podman-compose up -d ...)
sudo systemctl enable podman-restart.service
```

## Point the archiver at it

In the archiver's `.env`, with every exit on the same user (`socks`) and key:

```bash
FBARCHIVE_EXTRA_SSH_HOSTS=socks@box1.example.org:2222, socks@box2.example.org:2222
```

If the archiver checks host keys (`PARLAMONITOR_SSH_KNOWN_HOSTS` is set), add each
exit's line to that file: the line from `podman-compose logs`, with `[HOST]:PORT`
filled in, e.g. `[box1.example.org]:2222 ssh-ed25519 AAAA…`. The host key lives in
the `hostkey` volume, so a rebuild keeps it; `podman-compose down -v` deletes it,
and then the archiver needs the new line.

## Check it

From the archiver's machine:

```bash
ssh -p 2222 -i /path/to/tunnel_key -N -D 1080 socks@box1.example.org &
curl --socks5-hostname 127.0.0.1:1080 https://api.ipify.org; echo   # box1's public IP
kill %1
ssh -p 2222 -i /path/to/tunnel_key socks@box1.example.org         # "channel 0: open failed": no shell
```

Every exit should print a different IP. Two exits behind the same home connection
print the same one, and then they share one login wall and gain nothing.

## Change it

- **Keys:** edit `authorized_keys`, then `podman-compose restart`.
- **Port or allowed destinations:** edit `.env`, then `podman-compose down && podman-compose up -d`.
- **`sshd_config`, `entrypoint.sh` or `setup.sh`:** `./build.sh && podman-compose down && podman-compose up -d`.
  `podman-compose up -d` on its own keeps the old container, even on a new image.

## Notes

- With pasta, sshd sees the clients' real addresses (connections from the machine
  itself show up from its LAN address). If you run it on another network mode
  and the log shows every connection coming from one address, add
  `PerSourcePenalties no` to `sshd_config`. Otherwise the scanners' failed logins
  get that one address penalised, and the archiver with it.
- Each connection from the archiver logs `is not using a post-quantum key
  exchange algorithm`: paramiko has no ML-KEM yet. Harmless.
- `network_mode: pasta` is podman's. Under Docker (not tried), delete that line:
  its default bridge network gives the container a namespace of its own too.
- `BLOCK_LAN=0` runs it without the firewall, for a kernel where nftables will
  not run in a container. The entrypoint stops and says so when that is the case.
