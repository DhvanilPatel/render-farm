# Security and privacy

Treat every machine, input and account in a job as trusted. A scene builder is Python code. A render can load add-ons and reference external files. Only enable Blender auto-execution for a reviewed scene. Use a separate worker account with minimal privileges.

- The controller starts SSH and rsync. There is no render listener on the network. The worker must accept SSH. Reverse network access is a separate firewall and routing decision. See [setup](SETUP.md).
- The CLI enforces strict host key checks and disables forwarding. Keep your SSH config trusted and review aliases before use. Local control uses private Unix sockets. Processes running as the same user can control jobs.
- A remote or cloud job can send the scene's whole parent directory. Use a dedicated project folder, pack assets, and choose `--sync-file-only` when possible. The dry run shows the source and mode. It is not a full inventory of files. Exclusions cannot detect every secret. Explicit `exec --in` inputs are also transferred.
- An SSH workspace is a mirror. Directory sync can delete files on the worker in that workspace. Keep it disposable. Never aim two active jobs at the same workspace. Use separate output folders. Encoding can replace an existing movie.
- Returned rsync files go through private staging and regular-file checks. Image signatures, lease checks and size limits reduce mistakes. They do not establish that media is safe to open. Avoid untrusted workers.
- Modal requires an SDK, credentials, deployment and cloud uploads. Review the optional backend separately. Budget checks may lag actual spending. Check running containers and retained data in the provider account.
- Logs, CLI arguments and JSON can contain file paths, hostnames, usernames and profile names. Do not pass credentials in command arguments. Redact diagnostic reports before sharing them.

## Reporting a concern

Use GitHub's private vulnerability reporting option on the repository Security tab when available. Otherwise, request a private contact channel from the maintainer without disclosing sensitive details. Include the revision, operating systems, affected mode and a minimal safe reproduction. Keep secrets, private scenes, personal paths and raw diagnostic logs out of public issues.
