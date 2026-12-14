output "instance_id" {
  description = "OCID of the Oracle Cloud VM instance."
  value       = oci_core_instance.fondinsyn.id
}

output "public_ip" {
  description = "Public IPv4 address of the Oracle Cloud VM instance."
  value       = oci_core_instance.fondinsyn.public_ip
}

output "private_ip" {
  description = "Private IPv4 address of the Oracle Cloud VM instance."
  value       = oci_core_instance.fondinsyn.private_ip
}

output "compartment_id" {
  description = "Compartment OCID where the Fondinsyn resources reside."
  value       = var.compartment_id
}