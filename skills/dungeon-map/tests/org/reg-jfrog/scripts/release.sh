#!/bin/sh
set -e
REPO={ORG}.jfrog.io/docker-local
docker build -t $REPO/reg-jfrog-svc:$VERSION .
docker push $REPO/reg-jfrog-svc:$VERSION
