#!/bin/sh
# Turns a stock Alpine into the SSH exit image. Run as root inside it, with this
# directory's files at $1; both the Containerfile and build.sh use it.
set -eu
src=${1:?usage: setup.sh <dir with sshd_config and entrypoint.sh>}

apk add --no-cache openssh-server openssh-keygen nftables setpriv

# `adduser -D` locks the account ("!"), and sshd turns a locked account away even
# with a key; "*" means "no password" without locking it. A uid no host account
# is likely to have: the LAN firewall matches the forwards by it. (No ":" in the
# comment: it would shift the passwd fields.)
adduser -D -H -u 64022 -h /var/empty -s /sbin/nologin -g "SSH exit, TCP forwarding only" socks
sed -i 's/^socks:!:/socks:*:/' /etc/shadow

rm -f /etc/ssh/ssh_host_*
install -d -m 700 /etc/ssh/keys
install -m 644 "$src/sshd_config" /etc/ssh/sshd_config
install -m 755 "$src/entrypoint.sh" /usr/local/bin/ssh-exit
