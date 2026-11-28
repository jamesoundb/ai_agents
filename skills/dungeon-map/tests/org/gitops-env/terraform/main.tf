resource "google_cloud_run_v2_service" "api" {
  name     = "api"
  location = "europe-west1"
  template {
    containers {
      image = "{HOST}/{ORG}/svc-api:2.1.0"
    }
  }
}

resource "kubernetes_deployment_v1" "echo" {
  spec {
    template {
      spec {
        container {
          image = "hashicorp/http-echo:1.0"
        }
      }
    }
  }
}

resource "helm_release" "service" {
  name       = "service"
  repository = "http://{HOST}/api/packages/{ORG}/helm"
  chart      = "service-chart"
}

resource "helm_release" "cert_manager" {
  name       = "cert-manager"
  repository = "https://charts.jetstack.io"
  chart      = "cert-manager"
}
