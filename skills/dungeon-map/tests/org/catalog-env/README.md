# catalog-env

The catalog test environment: a helmfile release of the catalog chart and the indexer Job.
CI renders the Job with `envsubst` (INDEXER_FLAVOR=indexer) before applying it.
