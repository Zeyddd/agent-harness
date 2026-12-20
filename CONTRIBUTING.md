# Contributing

Issues and pull requests are welcome. The owner decides the direction of the project, so open an issue before a large change. Only the owner and people the owner adds can merge.

- Run the tests before you open a PR. Install the settings parser once, then run the suite from the repository root:

  ```sh
  python3 -m pip install -r adapters/requirements-jsonc.txt
  python3 -m unittest discover -s tests
  python3 -m unittest adapters.test_bindings
  ```

- Title the PR `type(scope): subject`, for example `fix(install): keep local commits on update`.
- A new third-party skill needs its licence in the skill folder and an entry in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- Keep personal names, paths and credentials out of commits.

AI-assisted PRs are welcome if a human ran the tests and can explain every change; I may close any PR without giving a reason.
