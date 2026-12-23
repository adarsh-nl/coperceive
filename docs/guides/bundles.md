# Result bundles

A result bundle is one `.cpbundle` file: the repro card, the score report, boxes for the chosen frames, and rendered previews. The recipient opens it read-only. Raw sensor files are off unless you pass `--include-raw`.

## Steps

```bash
coperceive bundle export RUN_ID \
  --root /data/demo/scenes \
  --predictions /data/demo/predictions \
  -o /data/results.cpbundle
```

`--root`, `--predictions`, and `-o` are required (`coperceive bundle export --help`). `--frames` defaults to `worst:6`.

Open a file you received with:

```bash
coperceive bundle open /data/results.cpbundle
```

Check the dataset licence before `--include-raw`. The bundle page says raw files are not included by default.

To carry the run's capsule (repro card version 2) instead of the version 1 card, add `--capsule`, and `--checkpoint FILE` when the checkpoint the run loaded is no longer at the path the run recorded. The run needs the job spec that `coperceive model run --slurm` wrote under the predictions root's `.slurm` folder. `repro/card.json` then holds the same bytes `coperceive repro export --capsule` writes. The capsule is checked, not rewritten, by the bundle's scrubber: if a value in it would be removed (also by an extra `--marker`), the export stops and names the field. See [Capsule of a cluster run](../eval.md#capsule-of-a-cluster-run).

## More detail

- [Result bundles](../bundles.md)
- [Repro card](../spec/repro-card.md)
- [Bundle schema](../spec/result-bundle.schema.json)
