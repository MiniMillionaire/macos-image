packer {
  required_version = ">= 1.14.0, < 2.0.0"

  required_plugins {
    tart = {
      version = "= 1.21.0"
      source  = "github.com/cirruslabs/tart"
    }
  }
}

variable "vm_name" {
  type = string
}

variable "expected_version" {
  type = string
}

variable "expected_build" {
  type = string
}

variable "guest_username" {
  type = string
}

variable "guest_password" {
  type      = string
  sensitive = true
}

source "tart-cli" "base" {
  vm_name            = var.vm_name
  headless           = true
  disable_vnc        = true
  recovery_partition = "keep"
  ssh_username       = var.guest_username
  ssh_password       = var.guest_password
  ssh_timeout        = "5m"
}

build {
  sources = ["source.tart-cli.base"]

  provisioner "shell" {
    timeout = "2m"
    environment_vars = [
      "EXPECTED_VERSION=${var.expected_version}",
      "EXPECTED_BUILD=${var.expected_build}",
      "GUEST_USERNAME=${var.guest_username}",
    ]
    script = "scripts/guest/configure-capture-reminder.py"
  }
}
