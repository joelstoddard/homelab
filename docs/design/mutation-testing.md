# Mutation testing

Branch coverage (`make test`, `.coveragerc`) shows which code no test runs. It
cannot show a test that runs code and checks nothing: `redact_rules.py` has
100% branch coverage, and 11 of its 34 mutants survive. Mutation testing makes
small changes to the code (a flipped comparison, a changed constant, a removed
`not`) and runs the tests against each one. A mutant the tests still pass on
is a behaviour no assertion pins.

## Design

`make mutation` installs `ansible/requirements-mutation.txt` (cosmic-ray and
its dependencies) into the Ansible venv and runs `scripts/mutation-test` with
`MUTATION_FLOOR`. The script copies `ansible/`, `kubernetes/` and `scripts/`
to a scratch directory, because cosmic-ray edits each module in place, and
then runs cosmic-ray once per module. Each module runs against only the tests
that cover it, named in the script's `targets` list, so one mutant costs one
small suite, not the whole repo's.

The run prints each module's killed count and every surviving mutant (file,
operator, occurrence), then fails when the overall kill rate is below the
floor. The floor is a ratchet, like the coverage floor: raise it as tests
improve, never lower it.

## Choices

- **cosmic-ray, not mutmut.** mutmut 3 runs tests only through pytest; every
  suite here is unittest, and cosmic-ray takes any test command.
- **`.py` modules only.** cosmic-ray reads `.py` files, so the extensionless
  `scripts/cluster-secrets` and `scripts/sops-recipients` are outside it.
  Renaming them was declined: it touches every caller for a tool that runs
  weekly.
- **Weekly, not per pull request.** A full run is about 500 mutants and 12
  minutes on a laptop. `.github/workflows/mutation.yaml` runs it on Monday
  mornings and on demand (`workflow_dispatch`); a failed run shows in Actions
  and sends the usual failure email.
- **Equivalent mutants count as survivors.** Some mutants change nothing a
  test could see, such as the index in `talos_redact.py`'s
  `sys.path.insert(0, …)`. They hold the rate below 100% for good, which the
  floor absorbs; no exclusion list exists to maintain.

## Adding a module

Add a `module|test directory|test file pattern` line to `targets` in
`scripts/mutation-test`. A new module lowers the overall rate when its tests
are weak, so the floor may need its own look in the same change.
