# Developer AI Profiles

A stored review can carry an advisory AI text about its developer. MR Guardian does not write
this text itself: an external tool sends it with `PUT /reviews/{review_id}/developer-profile`
(admin token required). See [Review feeds](api-review-feeds.md) for the format.

The profile never changes risk, findings, scores, or blocking status.

The [biweekly developer review](biweekly-developer-review-backend-ticket.md) replaced it: that
is the review the developer page shows.
