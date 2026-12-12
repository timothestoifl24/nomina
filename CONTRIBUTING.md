# Contributing to nomina.

Thanks for helping. Bug reports, fixes, documentation and ideas are all welcome.

**Please read these guidelines before you open a pull request.** Every pull request has to confirm that you've read and accept them (tick the box at the end of the pull request template).

## Branches

| Branch | Purpose |
|---|---|
| `main` | **Production.** Releases only, merged from `develop`. |
| `develop` | **Integration.** Reviewed pull requests are merged here first. |
| `feature/…`, `fix/…`, `docs/…` | Your work, branched from `develop`. |
| `hotfix/…` | Urgent production fixes, branched from `main` (maintainers only). |

Open your pull requests against **`develop`**. Pull requests from other branches into `main` are rejected by CI.

## Before you start

- **Found a security problem?** Don't open an issue. Report it privately as described in [SECURITY.md](.github/SECURITY.md).
- **Small fixes**, such as typos, obvious bugs and documentation, can go straight to a pull request.
- **Anything bigger**, such as a new feature or a change to the API or database schema: please open an issue first, so we can agree on the approach before you spend time on it.

## Making a change

1. **Fork and branch** from `develop`.
2. **Keep the scope small:** one topic per pull request.
3. **Add or update tests** for any change in behaviour. Tests live in `webui/tests/`.
4. **Update the docs** in `docs/` when something users see changes.
5. **Run the checks** from `webui/`:

   ```bash
   ruff check app tests
   ruff format --check app tests
   pytest
   ```

## Pull request labels

Labels are set automatically. Changed files add `area: …` labels, the "Type of change" and "AI usage" boxes add labels such as `bug`, `enhancement` or `ai-written`, and `security/*` and `hotfix/*` branches are labelled by name. At least one type of change has to be ticked.

## Accepting these guidelines

Tick "I have read and accept the contributing guidelines" in the pull request description. The **Guidelines accepted** check stays red until you do. By contributing, you agree that your contribution is licensed under the [GNU General Public License v3.0](LICENSE).
