# Working on Marina

Marina is a Linux host CLI for Boat. Keep secrets, application sources, dependency
archives and host state out of this repository. Use the standard library at runtime.
The canonical skill is in skills/t3-marina. It ships in the wheel.

Run `PYTHONPATH=src python3 -m unittest discover -s tests` for offline tests.
Run `bash -n` on each changed Bash file. For release work, build a wheel with
`uv build` and test its CLI and bundled skill in a disposable home. Live tests
consume included Boat compute and must stay within the user's authorization.
Never modify billing, publish application branches or delete existing VMs to test.

<!-- t3-marina:start -->
## Marina remote development

In T3 Code, check `marina context` before implementation. When it reports
`remote: true`, use the t3-marina skill and read `marina guide` on the host
when a guide is listed. This thread's Boat VM provides
isolation and replaces local worktree creation and local service startup.
Treat the shared checkout as read-only. Run `marina up`, inspect the selected
source and use `marina exec -- COMMAND`, `marina write` or `marina apply` for all
project work. Keep normal project wrappers, tests, reviews and delivery rules.
Review `marina diff` and checkpoint before stopping. For authorized commits use
`marina save` on a new branch. Finish with `marina down`. Never fall back to
editing the shared checkout when Marina is unavailable. Read-only questions
do not start compute. Other development environments keep their usual rules.
<!-- t3-marina:end -->
