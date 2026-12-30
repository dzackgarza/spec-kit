[doc("Show available recipes")]
[private]
default:
    @just --list

[doc("Run one Python test file or exact case.")]
test-file file case="":
    @ai-test-focus --runner pytest --file {{quote(file)}} {{if case == "" { "" } else { "--case " + quote(case) }}}

[doc("Run staged-file acceptance for this commit")]
[private]
test-commit:
    @ai-review-ci local-check --scope staged

[doc("Run outgoing-file acceptance for this push")]
[private]
test-push:
    @ai-review-ci local-check --scope push
