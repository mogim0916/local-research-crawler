# Model configuration

## Model setting

Choose the model using `claude --model claude-opus-5-5`.

## Effort setting

Use `--effort xhigh`. Supported effort levels include low, medium, high, and xhigh.

## Auto compact window

Use `--autocompact 1M` or `CLAUDE_CODE_AUTO_COMPACT_WINDOW=1000000`.
Compaction can occur before the nominal window to leave space for the response.

```shell
claude --model claude-opus-5-5 --effort xhigh --autocompact 1M
```
