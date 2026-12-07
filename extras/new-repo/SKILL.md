---
name: new-repo
description: Create a GitHub repository for the current project from the command line with gh and push it. Use when the user asks to create, publish, or set up a GitHub repo for a folder.
---

# Create a GitHub repo for the current folder

1. Run `gh auth status`. If not signed in, stop and tell the user to run `gh auth login`
   (it opens a browser, so they must do it themselves once per Mac).
2. If the folder is not a git repo, run `git init -b main`.
3. Make sure a `.gitignore` exists and covers secrets and local state for the stack
   (`.env`, `*.db`, keys, `node_modules/`, `.venv/`, browser profiles). Run `git status`
   and read the list of files before the first commit. If anything looks like a secret
   or credential, stop and ask.
4. If there are no commits yet, stage and commit with a short message.
5. Repo name: what the user said, otherwise the folder name. Visibility: private unless
   the user says public. Description: one line from the README if there is one.
6. Run:
   `gh repo create <name> --private --source=. --remote=origin --push --description "<desc>"`
   If `origin` already exists, ask before replacing it.
7. Report the URL from `gh repo view --json url -q .url`.
