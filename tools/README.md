# `tools/`

Build-time code generation and developer utilities.

- `gen_isa.py` — generates `src/isa_pkg.sv` and `docs/isa.md` from `isa/isa.yaml`

```sh
python tools/gen_isa.py          # regenerate
python tools/gen_isa.py --check  # verify committed files are current (CI)
```

- `check_site.py` — offline check of the static GitHub Pages site in `site/` (local
  links, fragments, assets, image alt text, placeholders, SVG XML, stale-run facts,
  11px minimum shipped font size, site size budget and current evidence docs)

```sh
python3 tools/check_site.py      # run locally and in CI
python3 -m http.server -d site 8000  # preview at http://localhost:8000/
```

Planned additions: trace and coverage helpers.
