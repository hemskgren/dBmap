package regional.authz_test

import rego.v1
import data.regional.authz

test_authenticated_reader_can_read_observations_but_not_change_them if {
	actions := {
		"observations.read",
		"analysis.scratch.read",
	}
	every action in actions {
		authz.allow with input as {
			"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
			"action": action,
			"resource": {"type": "observations"},
			"context": {},
		}
		authz.allow with input as {
			"subject": {"id": "admin-1", "role": "admin", "authenticated": true, "groups": [], "editable_groups": []},
			"action": action,
			"resource": {"type": "observations"},
			"context": {},
		}
	}
	every action in {
		"observations.database.read",
		"observations.reports.read",
		"observations.candidates.read",
		"observations.events.read",
		"observations.tracks.read",
		"events.read",
		"tracks.read",
		"analysis.scratch.write",
		"analysis.scratch.delete",
		"security.read",
	} {
		not authz.allow with input as {
			"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
			"action": action,
			"resource": {"type": "observations"},
			"context": {},
		}
	}
	not authz.allow with input as {
		"subject": {"id": "anonymous", "role": "member", "authenticated": false, "groups": [], "editable_groups": []},
		"action": "observations.read",
		"resource": {"type": "observations"},
		"context": {},
	}
}

test_authenticated_users_can_read_device_id_pools_but_only_admins_can_change_them if {
	authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "device_id_pools.read",
		"resource": {"type": "device_id_pools"},
		"context": {},
	}
	every action in {"device_id_pools.create", "device_id_pools.update", "device_id_pools.delete"} {
		not authz.allow with input as {
			"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
			"action": action,
			"resource": {"type": "device_id_pool", "id": "pool-1"},
			"context": {},
		}
	}
	every action in {"device_id_pools.create", "device_id_pools.update", "device_id_pools.delete"} {
		authz.allow with input as {
			"subject": {"id": "admin-1", "role": "admin", "authenticated": true, "groups": [], "editable_groups": []},
			"action": action,
			"resource": {"type": "device_id_pool", "id": "pool-1"},
			"context": {},
		}
	}
}

test_security_read_is_administrator_only if {
	authz.allow with input as {
		"subject": {"id": "admin-1", "role": "admin", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "security.read",
		"resource": {"type": "security"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "security.read",
		"resource": {"type": "security"},
		"context": {},
	}
}

test_admin_can_enroll_hubs if {
	authz.allow with input as {
		"subject": {"id": "admin-1", "role": "admin", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "hubs.enroll",
		"resource": {"type": "local_hubs"},
		"context": {},
	}
}

test_member_can_create_group_but_cannot_manage_members_or_status if {
	authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "groups.create",
		"resource": {"type": "groups"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": ["group-1"], "editable_groups": ["group-1"]},
		"action": "groups.members.update",
		"resource": {"type": "group", "id": "group-1"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": ["group-1"], "editable_groups": ["group-1"]},
		"action": "groups.status.update",
		"resource": {"type": "group", "id": "group-1"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "users.create",
		"resource": {"type": "users"},
		"context": {},
	}
}

test_member_can_read_individual_and_group_owned_device if {
	authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": ["group-1"], "editable_groups": ["group-1"]},
		"action": "device.read",
		"resource": {"type": "device", "owner_type": "user", "owner_id": "member-1"},
		"context": {},
	}
	authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": ["group-1"], "editable_groups": ["group-1"]},
		"action": "device.read",
		"resource": {"type": "device", "owner_type": "group", "owner_id": "group-1"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": ["group-1"], "editable_groups": ["group-1"]},
		"action": "device.read",
		"resource": {"type": "device", "owner_type": "user", "owner_id": "member-2"},
		"context": {},
	}
}

test_member_cannot_change_local_hub_records if {
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "hubs.update",
		"resource": {"type": "local_hub", "id": "hub-a"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "hubs.delete",
		"resource": {"type": "local_hub", "id": "hub-a"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "hubs.route.refresh",
		"resource": {"type": "local_hub", "id": "hub-a"},
		"context": {},
	}
	authz.allow with input as {
		"subject": {"id": "admin-1", "role": "admin", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "hubs.route.refresh",
		"resource": {"type": "local_hub", "id": "hub-a"},
		"context": {},
	}
	authz.allow with input as {
		"subject": {"id": "admin-1", "role": "admin", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "hubs.update",
		"resource": {"type": "local_hub", "id": "hub-a"},
		"context": {},
	}
	authz.allow with input as {
		"subject": {"id": "admin-1", "role": "admin", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "hubs.delete",
		"resource": {"type": "local_hub", "id": "hub-a"},
		"context": {},
	}
}

test_member_cannot_read_admin_reference_or_enroll_hub if {
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "device.admin_reference.read",
		"resource": {"type": "device", "owner_type": "user", "owner_id": "member-1"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "hubs.enroll",
		"resource": {"type": "local_hubs"},
		"context": {},
	}
}

test_group_viewer_can_read_but_cannot_manage_device if {
	authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": ["group-1"], "editable_groups": []},
		"action": "device.read",
		"resource": {"type": "device", "owner_type": "group", "owner_id": "group-1"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": ["group-1"], "editable_groups": []},
		"action": "device.metadata.update",
		"resource": {"type": "device", "owner_type": "group", "owner_id": "group-1"},
		"context": {},
	}
}

test_members_can_read_but_not_upload_or_flash_firmware if {
	authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "firmware.catalog.read",
		"resource": {"type": "firmware_catalog"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "firmware.catalog.upload",
		"resource": {"type": "firmware_catalog"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "firmware.deploy.flash.candidate.read",
		"resource": {"type": "firmware_catalog"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "firmware.deploy.flash.read",
		"resource": {"type": "firmware_catalog"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "firmware.build.manage",
		"resource": {"type": "firmware_catalog"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "firmware.catalog.promote",
		"resource": {"type": "firmware_catalog"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "firmware.catalog.unpromote",
		"resource": {"type": "firmware_catalog"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "firmware.catalog.delete",
		"resource": {"type": "firmware_catalog"},
		"context": {},
	}
}

test_device_manager_can_update_lifecycle_and_installation if {
	owned := {
		"subject": {"id": "member-1", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"resource": {"type": "device", "owner_type": "user", "owner_id": "member-1"},
		"context": {},
	}
	every action in ["device.lifecycle.update", "device.installation.update"] {
		authz.allow with input as object.union(owned, {"action": action})
	}
	not authz.allow with input as {
		"subject": {"id": "member-2", "role": "member", "authenticated": true, "groups": [], "editable_groups": []},
		"action": "device.lifecycle.update",
		"resource": {"type": "device", "owner_type": "user", "owner_id": "member-1"},
		"context": {},
	}
}

test_manual_registration_is_admin_only if {
	request := {
		"subject": {"id": "owner-one", "role": "member", "authenticated": true},
		"action": "device.registration.manual",
		"resource": {"type": "device", "owner_type": "user", "owner_id": "owner-one"},
		"context": {},
	}
	not authz.allow with input as request
	admin := {"id": "admin-one", "role": "admin", "authenticated": true}
	authz.allow with input as object.union(request, {"subject": admin})
}
