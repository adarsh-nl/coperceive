#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# A stand-in for ssh in the model code tests: fake_ssh.sh <ssh options> <destination> <command>.
# It runs the command with a local sh, as a login shell would, unless the destination is one of
# the two that fail as ssh does.
destination=
command=
for argument in "$@"; do
    destination=$command
    command=$argument
done
case "$destination" in
unreachable)
    echo "ssh: connect to host login.example.edu port 22: Connection refused" >&2
    exit 255
    ;;
drops)
    echo "client_loop: send disconnect: Broken pipe" >&2
    exit 255
    ;;
esac
exec sh -c "$command"
