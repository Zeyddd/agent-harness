# Security

Report a vulnerability privately with GitHub's private vulnerability reporting: open the Security tab of this repository and choose "Report a vulnerability". Please do not open a public issue for it.

In scope: the installer (`scripts/harness.py`, `scripts/transactions.py`, `adapters/`) and the guards (`scripts/hooks/guard_commands.py`, `adapters/merge_guard.py`, `scripts/safe_merge.py`), for example a way to write outside the files the installer owns, or a command the guards claim to refuse and let through.

Out of scope: the content of third-party skills (report those upstream, see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)) and commands the guards state they cannot see, such as ones built at run time.

Before you send a report, remove tokens, keys, personal paths and private repository names from it.
