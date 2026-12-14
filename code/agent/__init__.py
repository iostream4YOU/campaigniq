"""Campaign budget allocation agent.

The package is split into a deterministic core (evidence retrieval, metric
calculation, constraint extraction, allocation, validation) and a
provider-independent inference layer (``agent.inference``) used only for the
steps that need language or vision understanding.
"""
