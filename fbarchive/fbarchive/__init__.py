"""fbarchive — archive the Facebook pages of members of parliament.

Reads a CSV that links each representative (name, id) to one or more Facebook
pages, drives a real Chromium (Playwright) through each page's timeline with the
cookies of a logged-in account, and records every post it sees in SQLite:
normalised fields, every content version, engagement snapshots over time, the
raw GraphQL objects Facebook sent, the media files, and a minimal selection of
comments (the page's own comments first).
"""

__version__ = "0.1.0"
