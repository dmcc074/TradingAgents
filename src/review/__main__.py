"""python -m src.review [nightly options] — runs the overnight post-mortem (writes only candidates/ and reports/)."""

from src.review.nightly_postmortem import main

raise SystemExit(main())
