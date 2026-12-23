# Read staging versions from GitLab

Confirm each component ID, GitLab host, project path and staging environment
or release tag prefix with the user. Add the targets using the sample
`lib/dokimos/config.example.toml`. For releases, the prefix must identify
versions deployed to the intended staging environment.

The user signs in personally through glab. Keep credentials out of the
Workspace. Run doctor to check that glab is installed. The Run Report reads
the configured versions at start. If a lookup fails, record the gap and
follow the deployment guide.
