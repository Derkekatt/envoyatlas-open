# EnvoyAtlas

Play Diplomacy online, on maps you make yourself. This is the code behind **[envoyatlas.site](https://envoyatlas.site)**, a free hobby site from Norway without ads.

![A practice game on the map “Viking Age”: units, borders and the orders of every country as arrows](examples/viking-age.webp)

- **Make a map from a picture.** The site finds the regions, the coasts and who borders whom. You do the rest by hand: merge and split regions, draw canals, and place names, units and supply centres.
- **Make starting setups** with countries, colours, home centres and units.
- **Play** with friends or strangers: secret orders, deadlines, chat, spectators, and options such as fog of war.
- **Practise alone** against the computer, or give the orders for every country yourself.
- **Play on Discord** with a bot that takes orders, draws the map and reminds people.
- **Take the map with you** as a map package, or in the format of [5D Diplomacy With Multiverse Time Travel](https://github.com/Oliveriver/5d-diplomacy-with-multiverse-time-travel) or the Discord bot [DiplomacyGM](https://github.com/Imperial-Diplomacy/DiplomacyGM), which is also the format of Imperial Diplomacy.

The site is in British English and Norwegian.

## Try it on your own computer

You need [Python](https://www.python.org/downloads/) 3.12 or newer and [Go](https://go.dev/dl/) 1.24 or newer. Go builds the small program that decides the orders.

```bash
git clone https://github.com/Derkekatt/envoyatlas-open.git
cd envoyatlas-open
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
python -m pip install -r requirements-dev.txt
go -C engine/godipbridge mod download
python -c "import secrets, pathlib; pathlib.Path('config/local_settings.py').write_text('SECRET_KEY = ' + repr(secrets.token_urlsafe(64)))"
python manage.py build_translations
python manage.py migrate
python manage.py create_local_player anna
python manage.py runserver 127.0.0.1:8001
```

`create_local_player` asks for a password and gives the new player an example map. Log in at <http://127.0.0.1:8001/accounts/login/>, and then:

- play against the computer at <http://127.0.0.1:8001/practice/>
- open the example map, or make a new one, at <http://127.0.0.1:8001/workshop/>

Everything stays on your computer: the database is the file `db.sqlite3`, and no e-mail is sent.

Games with deadlines need a second window with `python manage.py run_game_worker --interval 10`. On Windows, `python scripts/desktop_workshop.py` opens the map workshop as a program of its own, without a login.

## Tests

```bash
python manage.py test home --parallel 4 --testrunner config.test_runner.FastTestRunner
python -m unittest discover -s scripts -p "test_*.py"
go -C engine/godipbridge test ./...
```

Some tests are skipped here, because they use two maps of the classic board that are not part of this copy.

## Where things are

| Folder | What is in it |
| --- | --- |
| `config/` | Settings and addresses |
| `home/` | The site: pages, maps, games, accounts and the Discord bot (Django) |
| `home/templates/`, `home/static/` | HTML, style sheets and JavaScript, without a framework |
| `engine/godipbridge/` | A small Go program around [GoDip](https://github.com/zond/godip), which decides the orders |
| `locale/` | The languages |
| `scripts/aimap/` | Makes a map from free map data and a short description. It is made for AI assistants, and so is its [guide](scripts/aimap/GUIDE.md) |
| `examples/` | The map “Viking Age” with a starting setup, as a map package. It is the one in the picture |

Good places to start reading:

| If you want to see … | … open |
| --- | --- |
| how a picture becomes regions | `home/image_import.py`, `home/geometry_repair.py` |
| how the site finds out who can move where | `home/connections.py`, `home/godip_export.py` |
| a map package | `home/map_package.py` |
| the files for 5D Diplomacy, and what that game demands of a map | `home/export_5d.py`, tried in the game itself by `scripts/try_in_5d_diplomacy.py` |
| the files for DiplomacyGM and Imperial Diplomacy | `home/export_diplomacygm.py`, tried in the bot's own code by `scripts/try_in_diplomacygm.py` |
| how the computer chooses its orders | `home/computer_player.py`, measured by `scripts/computer_tournament.py` |

The texts people see are written in Norwegian in the code. Their English versions are in `locale/contributions/`, and `python manage.py build_translations` stops if one is missing.

## How this project works

The site is developed in a private project that also holds the setup of the server. The code comes here with each release, so there is one commit for each version. Ideas, bug reports and changes are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md). Please report security problems as described in [SECURITY.md](SECURITY.md).

## Licence

The code and the example map are free under the [GNU Affero General Public License, version 3](LICENSE). In short: use it, change it and share it as you like, also for a site of your own. If other people use your version, they must be able to get its code under the same licence. The setting `DJANGO_SOURCE_CODE_URL` decides where the About page sends them.

The licence does not cover:

- **the name EnvoyAtlas and the logo** (`home/static/home/brand/` and the app icons). Please give your own site another name, another logo and your own terms and privacy policy.
- **the pictures in the guides and on the front page** (`home/static/home/guide/`, `landing-map.webp` and `share-1200x630.jpg`). They are here so that the pages work.
- **the DejaVu fonts** in `home/fonts/`, which have [their own free licence](home/fonts/LICENSE_DEJAVU.txt).

GoDip is made by [zond](https://github.com/zond) and others, and has the GNU General Public License, version 3. The coastline of the example map is from [Natural Earth](https://www.naturalearthdata.com/) (public domain).

Diplomacy is a trademark of Hasbro. EnvoyAtlas is not connected to, sponsored by or approved by Hasbro or Avalon Hill.

Copyright © 2026 Derkekatt
