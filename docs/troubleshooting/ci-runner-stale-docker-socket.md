# CI Runner: `permission denied` on `/sock/docker.sock` after an Unclean Boot

## Problem

After an unclean reboot of a runner node, `ci-runner` crash-looped until the pod went through a clean
stop. The `runner` container repeated:

```
Error: cannot ping the docker daemon. is it running? permission denied while trying to connect to the
docker API at unix:///sock/docker.sock
```

The `daemon` container stayed up and healthy: its probes only test that the socket file exists and
that `dockerd` is running.

## Root Cause

`/sock` is a disk-backed `emptyDir`. It lives as long as the pod object, so it survives node reboots
and container restarts. `dockerd` removes its socket file when it stops cleanly, but not when it is
killed (power cut, SIGKILL, OOM kill).

On the next start, with the stale file still there:

1. The daemon script's `while [ ! -S /sock/docker.sock ]` passed at once.
2. `chgrp 1001` and `chmod 660` changed the stale file.
3. `dockerd` unlinked it and created a new socket owned by `root:docker` (gid 2375), mode `660`.
4. The runner (uid 1001) could not open it.

The runner exits within seconds, normally before the daemon script's 5 s poll sees a `forgejo-runner`
process, so the script never stops `dockerd` and the socket is never fixed. The first attempt can
report `Cannot connect to the Docker daemon` instead: the runner container starts before the daemon
container and reaches the stale socket while nothing listens on it.

The script's own `cleanup` path (runner exits, or the daemon container gets SIGTERM) does not leave
the socket behind.

## How to Diagnose

```bash
# Group must be 1001. 2375 (the image's `docker` group) is the bug.
kubectl --context=grigri exec -n ci-runners <pod> -c daemon -- ls -ln /sock
kubectl --context=grigri logs -n ci-runners <pod> -c runner --previous
```

## Fix

Both runner StatefulSets:

- The daemon script runs `rm -f /sock/docker.sock` before it starts `dockerd-entrypoint.sh`. Nothing
  else can be serving that socket then: only this container creates it.
- The runner waits for `docker version` to succeed instead of testing `-S`. Containers of a pod
  restart independently, so a file test can still match the stale socket before the `rm`, or the new
  socket before `chgrp`. `test -w` is not enough either: a stale socket from a healthy run already
  has group 1001. The wait stays bounded (10 attempts, then the container exits) and logs the client
  error on each attempt.

Reproduced and verified locally with `docker:29.10.2`: a privileged container running the daemon
script extracted from the manifest, a named volume on `/sock`, and `docker kill -s KILL`.

On a pod without the fix, deleting the pod gives it a new `emptyDir`. That cancels a running job.
