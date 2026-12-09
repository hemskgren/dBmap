package regional.authz

import rego.v1

default allow := false

allow if {
	input.subject.authenticated == true
	input.subject.role == "admin"
}

# Names the Security read action. Administrator access is unchanged.
allow if {
	input.subject.authenticated == true
	input.subject.role == "admin"
	input.action == "security.read"
	input.resource.type == "security"
}

# Authenticated readers can read ordinary product data, including Observations
# reads. Writes, Security administration, credentials, and private keys stay denied.
allow if {
	input.subject.authenticated == true
	input.action in {
		"session.read",
		"hub.status.read",
		"users.read",
		"groups.read",
		"hubs.read",
		"devices.list",
		"registration_requests.read",
		"firmware.catalog.read",
		"firmware.deploy.flash.read",
		"observations.read",
		"observations.database.read",
		"observations.reports.read",
		"observations.candidates.read",
		"observations.events.read",
		"observations.tracks.read",
		"analysis.scratch.read",
	}
}

allow if {
	input.subject.authenticated == true
	input.subject.role == "member"
	input.action in {
		"groups.create",
		"firmware.catalog.read",
		"firmware.deploy.flash.read",
	}
}

allow if {
	input.subject.authenticated == true
	input.subject.role == "member"
	input.action == "device.read"
	owns_device
}

allow if {
	input.subject.authenticated == true
	input.subject.role == "member"
	input.action == "device.member_reference.read"
	owns_device
}

allow if {
	input.subject.authenticated == true
	input.subject.role == "member"
	input.action == "device.registration.request"
	owner_is_self_or_group_member
}

allow if {
	input.subject.authenticated == true
	input.subject.role == "member"
	input.action == "device.metadata.update"
	owns_device
	can_manage_current_owner
}

allow if {
	input.subject.authenticated == true
	input.subject.role == "member"
	input.action in {"device.lifecycle.update", "device.installation.update"}
	owns_device
	can_manage_current_owner
}

allow if {
	input.subject.authenticated == true
	input.subject.role == "member"
	input.action == "device.ownership.update"
	can_manage_current_owner
	new_owner_is_self_or_editable_group
}

owns_device if {
	input.resource.owner_type == "user"
	input.resource.owner_id == input.subject.id
}

owns_device if {
	input.resource.owner_type == "group"
	input.resource.owner_id in input.subject.groups
}

owner_is_self_or_group_member if {
	input.resource.owner_type == "user"
	input.resource.owner_id == input.subject.id
}

owner_is_self_or_group_member if {
	input.resource.owner_type == "group"
	input.resource.owner_id in input.subject.editable_groups
}

can_manage_current_owner if {
	input.resource.owner_type == "user"
	input.resource.owner_id == input.subject.id
}

can_manage_current_owner if {
	input.resource.owner_type == "group"
	input.resource.owner_id in input.subject.editable_groups
}

new_owner_is_self_or_editable_group if {
	input.context.new_owner_type == "user"
	input.context.new_owner_id == input.subject.id
}

new_owner_is_self_or_editable_group if {
	input.context.new_owner_type == "group"
	input.context.new_owner_id in input.subject.editable_groups
}
