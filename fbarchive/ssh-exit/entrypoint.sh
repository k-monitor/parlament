#!/bin/sh
# Starts the SSH exit (see README.md). Runs as root in the container: makes the
# host key on first start, installs ./authorized_keys for sshd, walls the
# forwarded connections off from the LAN, then gives up the capabilities only
# this script needed and becomes sshd.
set -eu

KEYS=/etc/ssh/keys                  # a volume: the host key outlives rebuilds
SRC=/config/authorized_keys         # ./authorized_keys, mounted read-only
AUTH=/run/authorized_keys           # what sshd reads (AuthorizedKeysFile)
ACCOUNT=socks
PERMIT_OPEN=${PERMIT_OPEN:-*:443 *:80}
BLOCK_LAN=${BLOCK_LAN:-1}

say() { echo "ssh-exit: $*"; }
die() { echo "ssh-exit: $*" >&2; exit 1; }

# --- host key ----------------------------------------------------------------
if [ ! -s "$KEYS/ssh_host_ed25519_key" ]; then
    err=$(ssh-keygen -q -t ed25519 -N '' -C ssh-exit -f "$KEYS/ssh_host_ed25519_key" 2>&1) ||
        die "cannot make the host key in $KEYS (it must be a volume, so the key outlives the container): $err"
    say "made a new host key"
fi

# --- authorized keys ---------------------------------------------------------
# Copied rather than pointed at, so sshd's StrictModes sees a root-owned file
# whoever owns ./authorized_keys on the host; and every key is pinned to
# forwarding only (`restrict` turns off everything, `port-forwarding` turns
# that one thing back on), whatever sshd_config says.
[ -r "$SRC" ] || die "cannot read ./authorized_keys (mounted at $SRC). Public keys are not secret: chmod 644 it"
install -d -m 755 "$AUTH"
tmp=$AUTH/.$ACCOUNT
: > "$tmp"
n=0
sed -e 's/\r$//' -e 's/^[[:space:]]*//' "$SRC" > "$AUTH/.in"
while IFS= read -r line || [ -n "$line" ]; do
    case $line in '' | '#'*) continue ;; esac
    case $line in
        ssh-* | ecdsa-* | sk-*) printf 'restrict,port-forwarding %s\n' "$line" ;;
        *)                      printf 'restrict,port-forwarding,%s\n' "$line" ;;   # has options already
    esac >> "$tmp"
    n=$((n + 1))
done < "$AUTH/.in"
rm -f "$AUTH/.in"
[ "$n" -gt 0 ] || die "./authorized_keys has no keys: put the archiver's public key in it (the .pub of its PARLAMONITOR_SSH_KEY_FILE)"
fps=$(ssh-keygen -l -f "$tmp" 2>&1) || die "./authorized_keys: $fps"
[ "$(printf '%s\n' "$fps" | grep -c .)" -eq "$n" ] ||
    die "./authorized_keys: $n lines, but only these read as keys:
$fps"
chmod 644 "$tmp"
mv "$tmp" "$AUTH/$ACCOUNT"

# --- LAN firewall ------------------------------------------------------------
# Only the forwarded connections are filtered: they are the ones the forwarding
# account's processes open (meta skuid). They may reach the container's DNS
# servers on port 53 and the internet; not loopback, private, link-local,
# CGNAT or multicast addresses, nor any network this machine is directly on
# (its IPv6 LAN prefix is public address space). PermitOpen already keeps them
# to ports 443 and 80; this keeps them off the router's and the NAS's.
if [ "$BLOCK_LAN" = 1 ]; then
    uid=$(id -u "$ACCOUNT")
    ns4=$(awk '$1 == "nameserver" && $2 !~ /:/ { printf "%s%s", s, $2; s = ", " }' /etc/resolv.conf)
    ns6=$(awk '$1 == "nameserver" && $2 ~ /:/ { sub(/%.*/, "", $2); printf "%s%s", s, $2; s = ", " }' /etc/resolv.conf)
    # on-link routes (no "via"): the networks this machine is on
    link4=$(ip -4 route show | awk '$1 ~ /\// && $2 == "dev" { printf ", %s", $1 }')
    link6=$(ip -6 route show | awk '$1 ~ /\// && $1 !~ /^fe80:/ && $2 == "dev" { printf ", %s", $1 }')
    {
        echo "table inet ssh_exit {"
        echo "  chain output {"
        echo "    type filter hook output priority 0; policy accept;"
        echo "    meta skuid != $uid accept"
        echo "    ct state established,related accept"
        [ -z "$ns4" ] || echo "    meta l4proto { tcp, udp } th dport 53 ip daddr { $ns4 } accept"
        [ -z "$ns6" ] || echo "    meta l4proto { tcp, udp } th dport 53 ip6 daddr { $ns6 } accept"
        echo "    ip daddr { 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16," \
             "172.16.0.0/12, 192.0.0.0/24, 192.168.0.0/16, 198.18.0.0/15, 224.0.0.0/3$link4 }" \
             "reject with icmpx admin-prohibited"
        echo "    ip6 daddr { ::/127, fc00::/7, fe80::/10, ff00::/8$link6 }" \
             "reject with icmpx admin-prohibited"
        echo "  }"
        echo "}"
    } > /run/ssh-exit.nft
    err=$(nft -f /run/ssh-exit.nft 2>&1) ||
        die "could not set up the LAN firewall (nftables): $err
Run with BLOCK_LAN=0 in .env to go without it: forwards may then reach this machine's LAN on the PERMIT_OPEN ports."
    lan="blocked (nameservers: ${ns4}${ns4:+${ns6:+, }}${ns6})"
elif [ "$BLOCK_LAN" = 0 ]; then
    lan="NOT blocked (BLOCK_LAN=0)"
else
    die "BLOCK_LAN must be 1 or 0, not '$BLOCK_LAN'"
fi

# --- go ----------------------------------------------------------------------
pub=$KEYS/ssh_host_ed25519_key.pub
say "host key $(ssh-keygen -l -f "$pub")"
say "known_hosts line: [HOST]:PORT $(cut -d' ' -f1,2 "$pub")   (HOST, PORT: how the archiver reaches this machine)"
printf '%s\n' "$fps" | while IFS= read -r fp; do say "authorized: $fp"; done
say "forwards allowed to: $PERMIT_OPEN; LAN: $lan"

# NET_ADMIN (the firewall) and SETPCAP (to drop it) were for this script only:
# out of the bounding and inheritable sets, sshd and its children never get them.
exec setpriv --bounding-set -net_admin,-setpcap --inh-caps -net_admin,-setpcap -- \
    /usr/sbin/sshd -D -e -o "PermitOpen=$PERMIT_OPEN"
