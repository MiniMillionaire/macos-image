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
variable "guest_username" {
  type = string
}
variable "guest_password" {
  type      = string
  sensitive = true
}
variable "expected_version" {
  type = string
}
variable "expected_build" {
  type = string
}

source "tart-cli" "repair" {
  vm_name            = var.vm_name
  headless           = true
  disable_vnc        = true
  recovery_partition = "keep"
  ssh_username       = var.guest_username
  ssh_password       = var.guest_password
  ssh_timeout        = "10m"
}

build {
  sources = ["source.tart-cli.repair"]

  provisioner "file" {
    source      = "${path.root}/../scripts/guest/fetch-recovery-installer.py"
    destination = "/tmp/macos-image-fetch-recovery-installer.py"
  }

  provisioner "shell" {
    timeout           = "90m"
    expect_disconnect = true
    skip_clean        = true
    remote_path       = "/tmp/macos-image-repair-slim-recovery.sh"
    environment_vars = [
      "EXPECTED_VERSION=${var.expected_version}", "EXPECTED_BUILD=${var.expected_build}",
      "GUEST_USERNAME=${var.guest_username}", "GUEST_PASSWORD=${var.guest_password}",
    ]
    script = "${path.root}/../scripts/guest/repair-slim-recovery.sh"
  }

  provisioner "shell" {
    pause_before        = "1m"
    start_retry_timeout = "90m"
    timeout             = "95m"
    inline = [
      "set -eu",
      "test \"$(sw_vers -productVersion)\" = '${var.expected_version}'",
      "test \"$(sw_vers -buildVersion)\" = '${var.expected_build}'",
      "test -f \"$HOME/.macos-image-repair-boot\"",
      "test \"$(sysctl -n kern.bootsessionuuid)\" != \"$(cat \"$HOME/.macos-image-repair-boot\")\"",
      "rm \"$HOME/.macos-image-repair-boot\"",
      "rm -f /tmp/macos-image-repair-slim-recovery.sh",
      "rm -f /tmp/macos-image-fetch-recovery-installer.py",
      "if test -f \"$HOME/.macos-image-recovery-installer.json\"; then cat \"$HOME/.macos-image-recovery-installer.json\"; rm \"$HOME/.macos-image-recovery-installer.json\"; fi",
    ]
  }
}
