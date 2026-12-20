"""A scanned PDF for CI's docker-ocr job: one page that is only a picture of text.

Run inside the OCR image (it has Pillow), fed on stdin, the PDF written to stdout:

    docker run --rm -i --entrypoint /app/.venv/bin/python docrag:ci-ocr - \
        < .github/ci/make_scanned_pdf.py > /tmp/scanned.pdf

A file rather than an inline ``python -c '...'``: a quote in the inline script's own
text ended the shell's quoting there, so Python ran a truncated script that wrote
nothing and exited 0 (the job then uploaded an empty file, from pass 28 to pass 42).
"""

import io
import sys

from PIL import Image, ImageDraw, ImageFont

page = Image.new("RGB", (1240, 1754), "white")
draw = ImageDraw.Draw(page)
font = ImageFont.load_default(size=56)
draw.text((120, 200), "Parking permits cost", fill="black", font=font)
draw.text((120, 300), "forty euros a month.", fill="black", font=font)
# Through memory: the PDF writer seeks in its output file, which a pipe can't do.
out = io.BytesIO()
page.save(out, format="PDF", resolution=150)
sys.stdout.buffer.write(out.getvalue())
