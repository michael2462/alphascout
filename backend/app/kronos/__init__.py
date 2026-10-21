"""kronos-test-v1: standalone, frozen evaluation of Kronos-small as a daily forecaster on the
m2-dev universe over the development window. Inference runs in the isolated environment under
`tools/kronos`; this package prepares inputs, freezes the protocol, and scores the stored
forecasts against predeclared baselines. Nothing here imports torch."""
