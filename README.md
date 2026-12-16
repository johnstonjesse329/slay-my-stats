# slay-my-stats

Slay the Spire 2 run analysis, focused on you and your progression rather than social stats.
[Upload your run history by hand](https://slay-my-stats.com/upload) or install the
[Slay My Stats mod](https://github.com/johnstonjesse329/slay-my-stats-mod#install) for automatic
uploads, detailed fight logs and in-game stats. Your profile lives at `/u/<name>`.

![Overview tab of a player profile](images/site-overview.png)

## What it does

- **Overview:** totals, the ascension tracker, win rates and records per character.
- **Runs:** every run with its path, fights, deck and relics floor by floor, and synergies in the final deck. Multiplayer runs show each player's copy.
- **Cards, Relics, Seeds:** how each card, relic and seed has done for you.
- **Filters, feedback and What's new** on every page.

The full page-by-page tour is in [docs/site-tour.md](docs/site-tour.md).

## Run it locally

```sh
python -m venv infra/.venv
infra\.venv\Scripts\pip install -r infra/requirements.txt
infra\.venv\Scripts\python.exe build_site.py                   # builds dist/
infra\.venv\Scripts\python.exe tools/serve_site.py --port 8123 # http://127.0.0.1:8123/
```

Tests: `infra\.venv\Scripts\python.exe -m unittest discover infra/tests`

More (local uploads, previews, the build tools) in [docs/development.md](docs/development.md).

## Deploys

Deploys go through `tools/ship.py` and the release train, never a hand-typed push: see
[Deploying](docs/development.md#deploying) and the [release train](docs/development.md#release-train).

## Docs

| Doc | What's in it |
| --- | --- |
| [docs/site-tour.md](docs/site-tour.md) | What each page and feature does |
| [docs/architecture.md](docs/architecture.md) | AWS layout, stored data, uploads, mod uploads, stats |
| [docs/development.md](docs/development.md) | Local setup, tests, deploying, releases |
| [docs/repository-layout.md](docs/repository-layout.md) | What lives where |
| [docs/game-data.md](docs/game-data.md) | Refreshing data after a game update |

## Contributing

Issues, bug reports and ideas are welcome. This is a passion project and I'd like to keep steering it,
so for anything bigger than a fix, please open an issue first.

## License

Code is [MIT](LICENSE), © 2026 Jesse Johnston. The game's art, card data and other assets are Mega Crit's,
from Slay the Spire 2, and aren't included here. This is a fan project, not affiliated with or endorsed by Mega Crit.
