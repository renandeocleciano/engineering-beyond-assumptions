"""Independent simulated payment provider for Experiment 005.

Owns a separate PostgreSQL database. Communicates with the Transaction API only
over HTTP. Laboratory fault injection is disabled unless PROVIDER_LAB is true.
"""
