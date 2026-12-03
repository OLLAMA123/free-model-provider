#!/bin/zsh
cd -- "${0:A:h}" || exit 1
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.opencode/bin:$HOME/.local/bin"
exec python3 gateway.py "$@"
