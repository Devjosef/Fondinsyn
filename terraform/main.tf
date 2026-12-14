locals {
  freeform_tags = {
    project     = "fondinsyn"
    environment = "development"
  }

  discovered_ad = try(data.oci_identity_availability_domains.ads.availability_domains[0].name, "AD-1")
  ad_name       = var.availability_domain != "" ? var.availability_domain : local.discovered_ad

  discovered_image = try(data.oci_core_images.ubuntu_aarch64.images[0].id, "ocid1.image.oc1..placeholder")
  image_id         = var.image_id != "" ? var.image_id : local.discovered_image
}

data "oci_identity_availability_domains" "ads" {
  compartment_id = var.compartment_id
}

data "oci_core_images" "ubuntu_aarch64" {
  compartment_id           = var.compartment_id
  operating_system         = "Canonical Ubuntu"
  operating_system_version = "24.04"
  shape                    = "VM.Standard.A1.Flex"
  sort_by                  = "TIMECREATED"
  sort_order               = "DESC"

  filter {
    name   = "display_name"
    values = ["^.*-aarch64-.*$"]
    regex  = true
  }
}

resource "oci_core_vcn" "fondinsyn" {
  compartment_id = var.compartment_id
  cidr_blocks    = ["10.40.0.0/16"]
  display_name   = "${var.name_prefix}-vcn"
  dns_label      = replace("${var.name_prefix}vcn", "-", "")
  freeform_tags  = local.freeform_tags
}

resource "oci_core_internet_gateway" "fondinsyn" {
  compartment_id = var.compartment_id
  vcn_id         = oci_core_vcn.fondinsyn.id
  display_name   = "${var.name_prefix}-igw"
  enabled        = true
  freeform_tags  = local.freeform_tags
}

resource "oci_core_route_table" "fondinsyn" {
  compartment_id = var.compartment_id
  vcn_id         = oci_core_vcn.fondinsyn.id
  display_name   = "${var.name_prefix}-rt"
  freeform_tags  = local.freeform_tags

  route_rules {
    destination       = "0.0.0.0/0"
    destination_type  = "CIDR_BLOCK"
    network_entity_id = oci_core_internet_gateway.fondinsyn.id
  }
}

resource "oci_core_security_list" "fondinsyn" {
  compartment_id = var.compartment_id
  vcn_id         = oci_core_vcn.fondinsyn.id
  display_name   = "${var.name_prefix}-sl"
  freeform_tags  = local.freeform_tags

  egress_security_rules {
    destination = "0.0.0.0/0"
    protocol    = "all"
    stateless   = false
  }

  ingress_security_rules {
    protocol  = "6"
    source    = var.ssh_allowed_cidr
    stateless = false

    tcp_options {
      min = 22
      max = 22
    }
  }
}

resource "oci_core_subnet" "fondinsyn" {
  compartment_id             = var.compartment_id
  vcn_id                     = oci_core_vcn.fondinsyn.id
  cidr_block                 = "10.40.1.0/24"
  display_name               = "${var.name_prefix}-public-subnet"
  dns_label                  = replace("${var.name_prefix}sub", "-", "")
  route_table_id             = oci_core_route_table.fondinsyn.id
  security_list_ids          = [oci_core_security_list.fondinsyn.id]
  prohibit_public_ip_on_vnic = false
  freeform_tags              = local.freeform_tags
}

resource "oci_core_instance" "fondinsyn" {
  availability_domain = local.ad_name
  compartment_id      = var.compartment_id
  display_name        = "${var.name_prefix}-vm"
  shape               = "VM.Standard.A1.Flex"
  freeform_tags       = local.freeform_tags

  shape_config {
    ocpus         = var.ocpus
    memory_in_gbs = var.memory_in_gbs
  }

  create_vnic_details {
    subnet_id        = oci_core_subnet.fondinsyn.id
    assign_public_ip = true
    hostname_label   = replace("${var.name_prefix}vm", "-", "")
  }

  source_details {
    source_type             = "image"
    source_id               = local.image_id
    boot_volume_size_in_gbs = var.boot_volume_size_in_gbs
  }

  metadata = {
    ssh_authorized_keys = var.ssh_public_key
  }

  lifecycle {
    ignore_changes = [
      source_details[0].source_id,
    ]
  }
}