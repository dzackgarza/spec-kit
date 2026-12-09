[doc("Show available recipes")]
[private]
default:
    @just --list

[doc("Run one Python test file or exact case.")]
test-file file case="":
    @ai-test-focus --runner pytest --file {{quote(file)}} {{if case == "" { "" } else { "--case " + quote(case) }}}
