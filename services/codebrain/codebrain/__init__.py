"""Migration Studio's local Code Brain: parses the monolith (and the migrated code) into a code graph, versioned by
commit, and answers the Studio over contracts/codebrain/v1. It is a separate service with its own storage: the
Studio never imports it or reads its tables, so it can be replaced by another Code Brain and deleted."""
