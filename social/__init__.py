"""Investedia social publishing pipeline.

select -> score -> caption -> render -> validate -> dedupe -> approval queue -> Buffer -> history.
Deterministic templates first; AI is optional and off by default. Nothing is sent to Buffer
unless a draft was approved by a person AND live publishing is switched on (SOCIAL_LIVE=1).
"""
