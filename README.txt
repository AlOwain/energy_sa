These are scripts that are of little to no novelty; they are written using an LLM[^1] with cursory revision by az@alowain.dev.

MIT License.

[1]: Just so you know how bad this is, I asked it to remove unnecessary attempts at compatibility with earlier data sources, and this was the resulting git diff --stat; it was supposed to be maybe a +30, (-200) diff.

> git diff --stat
 diesel.py | 469 +++++++++++++++++++++++++++++++++++++++++++++++++++++++++++-----------------------------------------
 petrol.py | 437 +++++++++++++++++++++++++++++++++++++++++++++++++++++----------------------------------------
 2 files changed, 524 insertions(+), 382 deletions(-)