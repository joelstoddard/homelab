terraform {
  required_version = ">= 1.7.0"
  required_providers {
    netbox = {
      source  = "netboxlabs/netbox"
      version = ">= 0.1.0"
    }
  }
}
