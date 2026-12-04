// Package clients holds the storefront's clients of other services.
package clients

import (
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
)

// Inventory dials the inventory service.
func Inventory() (*grpc.ClientConn, error) {
	return grpc.Dial("inventory-stub:50051", grpc.WithTransportCredentials(insecure.NewCredentials()))
}

// NewRecommender returns the recommender's base URL.
func NewRecommender(url string) string { return url }
