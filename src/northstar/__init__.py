"""Northstar BioLogistics ops pilot.

The package resolves incoming ops tickets in a fixed workflow. The model only
reads the ticket (intent and IDs). Code loads the records, applies the hard
gates, prepares preview cards for writes and records a JSON trace per ticket.
"""
