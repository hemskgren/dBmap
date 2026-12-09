package dbmap.authz

import rego.v1

default allow := false

# The local administrator is the break-glass role and may perform all API actions.
allow if {
	input.subject.authenticated == true
	input.subject.role == "admin"
}

# Names the Security read action. Administrator access is unchanged: the rule
# above already allows every authenticated admin action, and viewers are not listed.
allow if {
	input.subject.authenticated == true
	input.subject.role == "admin"
	input.action == "security.read"
	input.resource.type == "security"
}

# Local viewers can read shared product data and read-only diagnostics.
# Ordinary Observations reads are included. Writes and Security administration are not.
allow if {
	input.subject.authenticated == true
	input.subject.role == "viewer"
	input.action in {
		"session.read",
		"devices.list_summary",
		"nodes.read_detail",
		"nodes.lookup_chip",
		"hub.status.read",
		"operations.status.read",
		"operations.events.read",
		"operations.details.read",
		"operations.logs.read",
		"observations.read",
		"observations.database.read",
		"observations.reports.read",
		"observations.candidates.read",
		"observations.events.read",
		"observations.tracks.read",
		"users.read",
		"groups.read",
		"firmware.catalog.read",
		"analysis.scratch.read",
	}
}

# Authenticated external users may see the shared device summary, but not details.
allow if {
	input.subject.authenticated == true
	input.subject.role == "user"
	input.action == "devices.list_summary"
}

# An authenticated owner may read the device's detailed status. Configuration,
# lifecycle, ownership, and installation changes remain local-admin operations.
allow if {
	input.subject.authenticated == true
	input.subject.role == "user"
	input.action == "nodes.read_detail"
	input.resource.owner_id == input.subject.id
}

# Provisioning slots are consumed by pending devices and supplied as policy context.
allow if {
	input.subject.authenticated == true
	input.subject.role == "user"
	input.action == "provisioning.create"
	input.context.pending_device_count < input.context.provisioning_limit
}

# Regional service credentials can verify the linked Local Hub identity.
allow if {
	input.subject.authenticated == true
	input.subject.id == "regional-service"
	input.subject.role == "regional_service"
	input.action == "regional.integration.read"
	input.resource.type == "regional_integration"
}

# The Regional service can register devices and apply lifecycle and installation
# changes that remain authoritative on this Local Hub.
allow if {
	input.subject.authenticated == true
	input.subject.id == "regional-service"
	input.subject.role == "regional_service"
	input.resource.type == "nodes"
	input.action in {
		"nodes.lookup_chip",
		"nodes.create",
		"nodes.update_lifecycle",
		"nodes.update_installation",
	}
}

allow if {
	input.subject.authenticated == true
	input.subject.id == "regional-service"
	input.subject.role == "regional_service"
	input.resource.type == "users"
	input.action == "identities.import_regional"
}
