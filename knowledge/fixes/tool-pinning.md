# Pin reviewed tool descriptions

## What it stops
Tool poisoning through a compromised or silently updated MCP server.

## How it works
Review the tool list once and store a hash and the text of every description in a pins file, like a lock file. On every run, compare what the server sends with the pins. A changed description is replaced by the reviewed text and raised as an alert; a tool that was never reviewed is dropped.
