REGISTRY := nexus.{ORG}.example:8443

release:
	docker build -t $(REGISTRY)/reg-nexus-svc:$(VERSION) .
	docker push $(REGISTRY)/reg-nexus-svc:$(VERSION)
