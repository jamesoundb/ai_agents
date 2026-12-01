FROM golang:1.22 AS build
COPY . /src
FROM gcr.io/distroless/base
COPY --from=build /src/catalog-api /catalog-api
