#!/bin/sh
# Thin wrapper: stdin (hook JSON) passes straight through; stdout is only the hook JSON.
exec "${CONTEXTGIT_BIN:-contextgit}" hook
