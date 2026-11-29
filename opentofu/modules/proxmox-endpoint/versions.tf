terraform {
  required_version = ">= 1.7.0"
  required_providers {
    netbox = {
      source  = "e-breuninger/netbox"
      version = "~> 6.0"
    }
  }
}
