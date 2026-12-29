# Security policy

## Reporting a vulnerability

Please report security issues privately through GitHub's
[security advisory form](https://github.com/sunilmehta-si/k8s-inference-autoscaling-benchmark/security/advisories/new)
rather than in a public issue. You will get an answer within a week.

## What this project runs

- The package has no dependencies. The simulation, the reports and the comparisons make no network connection: they read
  a workload file or saved results and write result files. Three commands do, and are for the cluster stage only:
  `iab client` sends requests to the endpoint it is given, `iab forecaster` asks Prometheus and serves `/metrics` on a
  port, and `iab cluster-run` calls kubectl and refuses any kubectl context but `kind-iab`.
- Workflows start with a read-only token, pin third-party actions to commit SHAs, and run bash with pipefail.
- Dependabot proposes updates only after a release is 14 days old; security updates are not delayed.
- Every pull request is reviewed by [agentic-code-review-tool](https://github.com/sunilmehta-si/agentic-code-review-tool).
