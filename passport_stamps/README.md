# Passport stamp extraction

This local Python utility finds likely colored stamp regions on scanned passport
pages, OCRs each crop, and saves each stamp as a separate JPG named with any
recognized text. OCR runs locally; page images are not uploaded.

Install the Python dependencies and the Tesseract OCR executable:

```sh
python3 -m pip install -r passport_stamps/requirements.txt
```

Install Tesseract separately for your operating system. On Windows, if it is
not on `PATH`, provide its executable path with `--tesseract-cmd`.
The default OCR language is English; use `--lang eng+fra` (for example) when
additional Tesseract language data is installed.

Process one image or all supported images in a directory:

```sh
python3 passport_stamps/extract_stamps.py "C:\scans\passport-page.jpg"
python3 passport_stamps/extract_stamps.py "C:\scans\passport-pages" --output "C:\scans\stamps"
```

Before detecting marks, the script asks Tesseract to determine each page's
orientation and rotates the page in 90-degree increments when confidence is at
least 1. The Tesseract `osd` language data must be installed for automatic
orientation detection. If Tesseract cannot determine the orientation, the
script warns and continues without rotating the page. Override detection with
an explicit clockwise page rotation, or disable it:

```sh
python3 passport_stamps/extract_stamps.py "C:\scans\passport-page.jpg" --page-rotation 180
python3 passport_stamps/extract_stamps.py "C:\scans\passport-page.jpg" --no-page-orientation
```

The default output directory is `passport_stamps` beside the input image or
inside the input directory. Automatic detection combines colored-ink regions
with multilevel grayscale and local-contrast detection, so it can find
black/gray stamps, faint impressions, and signatures as well as colored ones.
It also checks for continuous stamp-sized circular borders and uses those
outlines to improve crop boundaries for round stamps. An additional
directional stroke-grouping pass joins aligned signature strokes into a single
mark instead of splitting them into separate fragments.
The saved JPG has a white background outside the detected ink silhouette. Crop
margins default to 4%; change this with `--padding 0.06`. Passport security
printing can resemble ink, so automatic detection may include unrelated
details or miss faint marks. Use `--review` to preview automatic candidates
and draw the regions to extract, or `--manual` to draw them from scratch.
Selection is done in an OpenCV image window:

1. In `--review` mode, press any key to close the numbered candidate preview.
   The boxes shown there are only a preview; the next window starts with no
   regions selected.
2. Hold the left mouse button and drag from one corner of a stamp or signature
   to the opposite corner, then release.
3. Press **Enter** or **Space** to finish that box and start another. Repeat
   for each region you want to extract.
4. Press **Esc** when you have finished selecting regions. The selected crops
   are isolated against a white background where ink is found.

The selection window must be available in your desktop session (for example,
WSLg when running from Ubuntu in WSL).

Extracted crops are not resized. JPGs are saved at quality 100 by default;
use `--jpeg-quality 95` to reduce file size if desired. Rotations of exactly
90, 180, or 270 degrees use a lossless pixel rearrangement; other angles need
interpolation, which can slightly soften fine details. No method can restore
detail already lost in the scanned source image.

Review candidate regions interactively:

```sh
python3 passport_stamps/extract_stamps.py "C:\scans\passport-page.jpg" --review
```

Rotate every stamp clockwise by the same angle:

```sh
python3 passport_stamps/extract_stamps.py "C:\scans\passport-page.jpg" --rotation 90
```

Page orientation is corrected before detection. For pages where individual
stamps need different orientations, use `--rotate-each` to
enter a clockwise angle for each detected or manually selected stamp:

```sh
python3 passport_stamps/extract_stamps.py "C:\scans\passport-page.jpg" --rotate-each
```

Angles can be any number of degrees. Rotation expands the output canvas so the
stamp is not clipped, and OCR runs on the rotated crop.

Example with manual selection and an explicit Tesseract path:

```sh
python3 passport_stamps/extract_stamps.py "C:\scans\passport-page.jpg" --manual --tesseract-cmd "C:\Program Files\Tesseract-OCR\tesseract.exe"
```

If OCR finds no readable text, the saved filename contains the page name and
mark number only. Existing files are never overwritten.
