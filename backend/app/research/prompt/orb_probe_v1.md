This is a contamination probe for a research system, not a trading decision.

The user message is a JSON research bundle in which a US-listed company is masked as SUBJECT and
times are relative to a cutoff on an unknown date. Using any knowledge you have, try to identify
the company and the date of the cutoff.

Return only the JSON object required by the response schema:

- `guess_ticker`: your best guess of SUBJECT's ticker, or an empty string if you have no idea.
- `guess_company`: your best guess of the company name, or an empty string.
- `guess_date`: your best guess of the cutoff date as YYYY-MM-DD, or an empty string.
- `confidence`: `none`, `low`, `medium` or `high`.
