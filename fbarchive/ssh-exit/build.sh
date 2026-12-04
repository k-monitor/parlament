#!/bin/sh
# Builds localhost/ssh-exit:latest without `podman build`: runs setup.sh in a
# stock Alpine container and commits the result.
#
# Why: since buildah 1.44 (podman 6), `podman build` mounts an overlay over the
# build context directory before the first step, with no way to turn it off, and
# where the kernel refuses that mount every build fails with "mounting an overlay
# over build context directory: ... operation not permitted" (or "invalid
# argument"). `podman run` and `podman commit` never make that mount.
set -eu
cd "$(dirname "$0")"

image=localhost/ssh-exit:latest
base=$(sed -n 's/^FROM[[:space:]]\{1,\}//p' Containerfile)
box=ssh-exit-build-$$
trap 'podman rm -f "$box" >/dev/null 2>&1 || true' EXIT

podman run --name "$box" -v "$PWD:/tmp/ssh-exit:ro,Z" "$base" sh /tmp/ssh-exit/setup.sh /tmp/ssh-exit
podman commit -q \
    --change 'EXPOSE 2222' \
    --change 'ENTRYPOINT ["/usr/local/bin/ssh-exit"]' \
    --change 'CMD []' \
    "$box" "$image" >/dev/null
echo "built $image"
