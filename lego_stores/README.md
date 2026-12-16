# LEGO Store summaries

This Python utility uses headless Chromium to load the JavaScript-rendered [LEGO Store Directory](https://www.lego.com/en-us/stores/directory), visits its store pages at a modest rate, and writes a Markdown list with each store's name, address, phone number, and opening hours when available.

Run it directly; the first launch creates an isolated `.venv` in `lego_stores`, installs the Python dependencies, downloads Chromium, and then starts the scraper:

```sh
python3 lego_stores/scrape_stores.py --limit 5 --output stores.md
```

Later launches reuse the environment and browser. On Ubuntu/WSL, if Chromium reports missing system libraries, install them once with `sudo lego_stores/.venv/bin/python -m playwright install-deps chromium` and run the scraper again. If Python reports that `venv` is unavailable, install it with `sudo apt install python3-venv`.

The scraper prints progress to stderr while it prepares the browser, loads the directory, and processes each store, so long runs visibly advance without mixing status messages into Markdown written to stdout.

Output uses a compact store-list format: the bold store name, address, and phone on the first line, followed by opening hours on the next line. Matching hours for consecutive days are grouped into a day range, and 24-hour times are converted to AM/PM.

Scrape a single store:

```sh
python3 lego_stores/scrape_stores.py --store-url https://www.lego.com/en-us/stores/store/5th-avenue
```

Scrape directory entries (the full directory can make many requests):

```sh
python3 lego_stores/scrape_stores.py --limit 5 --output stores.md
```

Filter the directory by country and/or state/province. Matching is case-insensitive; U.S. state names and two-letter abbreviations are interchangeable. Use the country name or code from the store's page; common U.S. and Canada aliases are recognized. When a location filter is used, `--limit` caps the number of matching stores, not the number of pages checked:

```sh
python3 lego_stores/scrape_stores.py --country US --state NY --output new-york-stores.md
python3 lego_stores/scrape_stores.py --country Canada --limit 10 --output canadian-stores.md
```

Filtering requires reading store-page address data. Previously cached pages are reused; otherwise pages are fetched until the requested number of matches is found or the directory is exhausted.

The scraper saves the raw directory page, its discovered store URLs, and each fetched store page to `lego_stores/store_cache.json`. Subsequent runs reuse cached pages and fetch only pages that are missing, so you can adjust the export format without re-requesting already cached pages. To guarantee a run makes no network requests, use `--cache-only`:

```sh
python3 lego_stores/scrape_stores.py --cache-only --output stores.md
```

Use `--refresh` to fetch the selected directory/store pages again and update their cached copies, preserving other cached pages. Use `--cache-file PATH` to choose another cache location. A run with `--limit` caches only the selected store pages; a later run without the limit fetches and caches any remaining stores.

If you already saved rendered directory HTML, pass it with `--input` to avoid loading the directory again. Store pages are still loaded with Chromium unless they are already cached:

```sh
python3 lego_stores/scrape_stores.py --input directory.html --limit 5
```

Summaries are best-effort and include only fields available in the fetched page. Increase the default 0.5-second pause between store pages with `--delay`. Run the focused tests with:

```sh
python3 -m unittest discover -s lego_stores
```

The test command uses the current Python environment and does not trigger dependency setup.
