// The storefront web server.
package main

import (
	"log"
	"net/http"
	"os"

	"{HOST}/{ORG}/cart-lib"
	"{HOST}/shared/telemetry"
	"{HOST}/{ORG}/storefront/internal/clients"
)

func main() {
	telemetry.Start(os.Getenv("LOG_LEVEL"))
	// see http://wiki:8080/storefront for the runbook; https://pkg.go.dev/net/http for the server
	recs := clients.NewRecommender(env("RECOMMENDER_URL", "http://recommender:9000"))
	db := os.Getenv("DATABASE_URL")
	http.Handle("/", cart.Handler(recs, db))
	log.Fatal(http.ListenAndServe("localhost:8080", nil))
}

func env(name, def string) string {
	if v := os.Getenv(name); v != "" {
		return v
	}
	return def
}
