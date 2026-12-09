# LEGO Store summaries

This Python utility collects store-page links from the [LEGO Store Directory](https://www.lego.com/en-us/stores/directory), visits each page at a modest rate, and writes a Markdown list with the store name, address, phone number, and opening hours when those details are published in the page's structured data or metadata.

Output uses a compact store-list format: the bold store name, address, and phone on the first line, followed by opening hours on the next line. Matching hours for consecutive days are grouped into a day range, and 24-hour times are converted to AM/PM.

Scrape a single store:

```sh
python3 lego_stores/scrape_stores.py --store-url https://www.lego.com/en-us/stores/store/5th-avenue
```

Scrape directory entries (the full directory can make many requests):

```sh
python3 lego_stores/scrape_stores.py --limit 5 --output stores.md
```

The scraper saves the raw directory page and each fetched store page to `lego_stores/store_cache.json`. Subsequent runs reuse cached pages and fetch only pages that are missing, so you can adjust the export format without re-requesting already cached pages. To guarantee a run makes no network requests, use `--cache-only`:

```sh
python3 lego_stores/scrape_stores.py --cache-only --output stores.md
```

Use `--refresh` to fetch the selected directory/store pages again and update their cached copies, preserving other cached pages. Use `--cache-file PATH` to choose another cache location. A run with `--limit` caches only the selected store pages; a later run without the limit fetches and caches any remaining stores.

The directory may render store links dynamically. If a normal fetch yields no links, save the rendered directory HTML and pass it with `--input`:

```sh
python3 lego_stores/scrape_stores.py --input directory.html --limit 5
```

Summaries are best-effort and include only fields available in the fetched page. Increase the default 0.5-second pause between store pages with `--delay`. Run the focused tests with:

```sh
python3 -m unittest discover -s lego_stores
```
