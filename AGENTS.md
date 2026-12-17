# Working on Fleet

Fleet is a Linux host CLI for Boat. Keep secrets, application sources, dependency
archives and host state out of this repository. Use the standard library at runtime.
The canonical skill is in skills/boat-fleet. It ships in the wheel.

Run `PYTHONPATH=src python3 -m unittest discover -s tests` for offline tests.
Run `bash -n` on each changed Bash file. For release work, build a wheel with
`uv build` and test its CLI and bundled skill in a disposable home. Live tests
consume included Boat compute and must stay within the user's authorization.
Never modify billing, publish application branches or delete existing VMs to test.

<!-- boat-fleet:start -->
## Fleet remote development

In T3 Code, check `fleet context` before implementation. When it reports
`remote: true`, use the boat-fleet skill. This thread's Boat VM provides
isolation and replaces local worktree creation and local service startup.
Treat the shared checkout as read-only. Run `fleet up`, inspect the selected
source and use `fleet exec -- COMMAND`, `fleet write` or `fleet apply` for all
project work. Keep normal project wrappers, tests, reviews and delivery rules.
Review `fleet diff` and checkpoint before stopping. For authorized commits use
`fleet save` on a new branch. Finish with `fleet down`. Never fall back to
editing the shared checkout when Fleet is unavailable. Read-only questions
do not start compute. Other development environments keep their usual rules.
<!-- boat-fleet:end -->
