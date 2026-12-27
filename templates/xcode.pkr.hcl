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

variable "disk_size_gb" {
  type = number
}

variable "xcode_version" {
  type = string
}

variable "xcode_archive" {
  type = string
}

variable "runtime_requirements" {
  type    = string
  default = "null"
}

variable "xcode_components" {
  type    = list(string)
  default = []
}

variable "xcode_excluded_platforms" {
  type    = list(string)
  default = []
}

variable "xcode_platform_architecture" {
  type    = string
  default = ""
}

variable "xcode_platforms" {
  type    = list(string)
  default = []
}

variable "guest_username" {
  type = string
}

variable "guest_password" {
  type      = string
  sensitive = true
}

variable "runtime_cache_workspace" {
  type    = string
  default = ""
}

variable "tool_inputs_workspace" {
  type    = string
  default = ""
}

source "tart-cli" "xcode" {
  vm_name            = var.vm_name
  headless           = true
  recovery_partition = "keep"
  run_extra_args = concat(
    var.runtime_cache_workspace == "" ? [] : ["--dir=RuntimeInputs:${var.runtime_cache_workspace}:ro"],
    var.tool_inputs_workspace == "" ? [] : ["--dir=ToolInputs:${var.tool_inputs_workspace}:ro"],
  )
  ssh_username = var.guest_username
  ssh_password = var.guest_password
  ssh_timeout  = "10m"
}

build {
  sources = ["source.tart-cli.xcode"]

  provisioner "shell" {
    timeout          = "5m"
    environment_vars = ["TARGET_DISK_SIZE_GB=${var.disk_size_gb}", "APFS_RESIZE_ACTION=grow"]
    script           = "scripts/guest/grow-filesystem.sh"
  }

  provisioner "shell" {
    timeout          = "5m"
    environment_vars = ["TARGET_DISK_SIZE_GB=${var.disk_size_gb}", "APFS_RESIZE_ACTION=verify"]
    script           = "scripts/guest/grow-filesystem.sh"
  }

  provisioner "file" {
    source      = "data/Brewfile.xcode"
    destination = "/tmp/Brewfile.xcode"
  }

  provisioner "file" {
    content     = var.runtime_requirements
    destination = "/tmp/native-xcode-inputs.json"
  }

  provisioner "file" {
    source      = "scripts/guest/install-pinned-xcode-tools.sh"
    destination = "/tmp/install-pinned-xcode-tools.sh"
  }

  provisioner "file" {
    source      = "scripts/guest/finalize-simulator-runtimes.py"
    destination = "/tmp/finalize-simulator-runtimes.py"
  }

  provisioner "file" {
    source      = var.xcode_archive
    destination = "/Users/${var.guest_username}/Downloads/Xcode_${var.xcode_version}.xip"
  }

  provisioner "shell" {
    environment_vars = [
      "GUEST_USERNAME=${var.guest_username}",
      "XCODE_RUNTIME_CACHE=${var.runtime_cache_workspace != ""}",
      "XCODE_PINNED_TOOLS=${var.tool_inputs_workspace != ""}",
      "XCODE_COMPONENTS=${join(",", var.xcode_components)}",
      "XCODE_EXCLUDED_PLATFORMS=${join(",", var.xcode_excluded_platforms)}",
      "XCODE_PLATFORM_ARCHITECTURE=${var.xcode_platform_architecture}",
      "XCODE_PLATFORMS=${join(",", var.xcode_platforms)}",
      "XCODE_VERSION=${var.xcode_version}",
    ]
    scripts = [
      "scripts/guest/install-xcode.sh",
      "scripts/guest/install-mobile-tools.sh",
      "scripts/guest/install-mobile-gems.sh",
      "scripts/guest/cleanup-build.sh",
      "scripts/guest/verify-xcode.sh",
      "scripts/guest/clean-desktop.sh",
    ]
  }
}
