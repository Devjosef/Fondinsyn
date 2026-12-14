variable "compartment_id" {
  description = "OCI compartment OCID where the VM and network resources are created."
  type        = string
}

variable "region" {
  description = "OCI region hosting the Always Free Ampere A1 VM."
  type        = string
  default     = "eu-stockholm-1"
}

variable "availability_domain" {
  description = "Optional availability domain name; if empty, the first available domain in the region is selected."
  type        = string
  default     = ""
}

variable "name_prefix" {
  description = "Lowercase name prefix for OCI resources."
  type        = string
  default     = "fondinsyn-oci"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,19}[a-z0-9]$", var.name_prefix)) && !strcontains(var.name_prefix, "--")
    error_message = "Use 3-21 lowercase letters, digits or single hyphens; start with a letter and end with a letter or digit."
  }
}

variable "ssh_public_key" {
  description = "SSH public key string authorized to connect to the VM instance."
  type        = string
  sensitive   = true

  validation {
    condition     = length(trimspace(var.ssh_public_key)) > 0
    error_message = "ssh_public_key must not be empty."
  }
}

variable "ocpus" {
  description = "Number of OCPUs for the VM.Standard.A1.Flex instance (Always Free allows up to 4 total)."
  type        = number
  default     = 2

  validation {
    condition     = var.ocpus > 0 && var.ocpus <= 4
    error_message = "ocpus must be greater than 0 and at most 4 to stay within Always Free A1 limits."
  }
}

variable "memory_in_gbs" {
  description = "Memory in GBs for the VM.Standard.A1.Flex instance (Always Free allows up to 24 GB total)."
  type        = number
  default     = 12

  validation {
    condition     = var.memory_in_gbs > 0 && var.memory_in_gbs <= 24
    error_message = "memory_in_gbs must be greater than 0 and at most 24 to stay within Always Free A1 limits."
  }
}

variable "boot_volume_size_in_gbs" {
  description = "Boot volume size in GBs (OCI Always Free includes up to 200 GB total block volume storage)."
  type        = number
  default     = 50

  validation {
    condition     = var.boot_volume_size_in_gbs >= 50 && var.boot_volume_size_in_gbs <= 200
    error_message = "boot_volume_size_in_gbs must be between 50 and 200 GB."
  }
}

variable "image_id" {
  description = "Optional custom or explicit OCI image OCID for VM.Standard.A1.Flex; leave empty to look up latest Canonical Ubuntu 22.04/24.04 aarch64 image."
  type        = string
  default     = ""
}

variable "ssh_allowed_cidr" {
  description = "CIDR block allowed to reach TCP port 22 (for example, \"203.0.113.10/32\")."
  type        = string
}
