package dbmap.authz_test

import rego.v1
import data.dbmap.authz

test_security_read_is_administrator_only if {
	authz.allow with input as {
		"subject": {"id": "local-admin", "role": "admin", "authenticated": true},
		"action": "security.read",
		"resource": {"type": "security"},
		"context": {},
	}
	every role in ["viewer", "user", "regional_service"] {
		subject := {"id": "local-viewer", "role": role, "authenticated": true}
		not authz.allow with input as {
			"subject": subject,
			"action": "security.read",
			"resource": {"type": "security"},
			"context": {},
		}
	}
}

test_admin_can_perform_any_action if {
	authz.allow with input as {
		"subject": {"id": "local-admin", "role": "admin", "authenticated": true},
		"action": "nodes.update_lifecycle",
		"resource": {"type": "nodes", "id": "EAR-001"},
		"context": {},
	}
}

test_viewer_can_read_hub_status if {
	authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "hub.status.read",
		"resource": {"type": "hub"},
		"context": {},
	}
}

test_viewer_and_admin_can_read_observations_diagnostics_directly if {
	actions := {
		"observations.read",
		"observations.database.read",
		"observations.reports.read",
		"observations.candidates.read",
		"observations.events.read",
		"observations.tracks.read",
		"analysis.scratch.read",
	}
	every action in actions {
		authz.allow with input as {
			"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
			"action": action,
			"resource": {"type": "observations"},
			"context": {},
		}
		authz.allow with input as {
			"subject": {"id": "local-admin", "role": "admin", "authenticated": true},
			"action": action,
			"resource": {"type": "observations"},
			"context": {},
		}
	}
	every action in {"observations.database.write", "observations.reports.write", "analysis.scratch.write", "analysis.scratch.delete"} {
		not authz.allow with input as {
			"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
			"action": action,
			"resource": {"type": "observations"},
			"context": {},
		}
	}
	not authz.allow with input as {
		"subject": {"id": "anonymous", "role": "viewer", "authenticated": false},
		"action": "observations.database.read",
		"resource": {"type": "observations"},
		"context": {},
	}
}

test_viewer_can_read_operations_status_events_details_and_logs if {
	authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "operations.status.read",
		"resource": {"type": "operations"},
		"context": {},
	}
	authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "operations.events.read",
		"resource": {"type": "operations"},
		"context": {},
	}
	authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "operations.details.read",
		"resource": {"type": "operations"},
		"context": {},
	}
	authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "operations.logs.read",
		"resource": {"type": "operations"},
		"context": {},
	}
}

test_viewer_can_read_summary_and_session if {
	authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "session.read",
		"resource": {"type": "device_summaries"},
		"context": {},
	}
	authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "devices.list_summary",
		"resource": {"type": "device_summaries"},
		"context": {},
	}
}

test_viewer_can_read_detail_but_not_write if {
	authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "nodes.read_detail",
		"resource": {"type": "nodes", "id": "EAR-001"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "nodes.create",
		"resource": {"type": "nodes"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "nodes.update_installation",
		"resource": {"type": "nodes", "id": "EAR-001"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "nodes.update_lifecycle",
		"resource": {"type": "nodes", "id": "EAR-001"},
		"context": {},
	}
}

test_viewer_can_read_users_and_groups_but_not_manage_them if {
	authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "users.read",
		"resource": {"type": "users"},
		"context": {},
	}
	authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "groups.read",
		"resource": {"type": "groups"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "users.create",
		"resource": {"type": "users"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "users.identities.link",
		"resource": {"type": "users", "id": "user-123"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "users.update_status",
		"resource": {"type": "users", "id": "user-123"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "groups.create",
		"resource": {"type": "groups"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "groups.update",
		"resource": {"type": "groups", "id": "group-123"},
		"context": {},
	}
}

test_viewer_can_read_firmware_catalog_but_not_upload_or_promote if {
	authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "firmware.catalog.read",
		"resource": {"type": "firmware_catalog"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "firmware.catalog.upload",
		"resource": {"type": "firmware_catalog"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "firmware.catalog.promote",
		"resource": {"type": "firmware_catalog"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "firmware.deploy.select",
		"resource": {"type": "nodes", "id": "OUT-001", "owner_id": null},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "firmware.deploy.attempt.read",
		"resource": {"type": "nodes", "id": "OUT-001", "owner_id": null},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "firmware.deploy.attempt.start",
		"resource": {"type": "nodes", "id": "OUT-001", "owner_id": null},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "firmware.deploy.attempt.update",
		"resource": {"type": "nodes", "id": "OUT-001", "owner_id": null},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "firmware.deploy.flash.read",
		"resource": {"type": "firmware_catalog"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "nodes.update_hardware",
		"resource": {"type": "nodes", "id": "OUT-001", "owner_id": null},
		"context": {},
	}
}

test_owner_can_read_owned_device if {
	authz.allow with input as {
		"subject": {"id": "user-123", "role": "user", "authenticated": true},
		"action": "nodes.read_detail",
		"resource": {"type": "nodes", "id": "EAR-001", "owner_id": "user-123"},
		"context": {},
	}
}

test_owner_cannot_change_device_configuration_or_installation if {
	not authz.allow with input as {
		"subject": {"id": "user-123", "role": "user", "authenticated": true},
		"action": "nodes.update_desired",
		"resource": {"type": "nodes", "id": "EAR-001", "owner_id": "user-123"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "user-123", "role": "user", "authenticated": true},
		"action": "nodes.update_installation",
		"resource": {"type": "nodes", "id": "EAR-001", "owner_id": "user-123"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "user-123", "role": "user", "authenticated": true},
		"action": "nodes.update_ownership",
		"resource": {"type": "nodes", "id": "EAR-001", "owner_id": "user-123"},
		"context": {},
	}
}

test_user_can_read_shared_device_summary if {
	authz.allow with input as {
		"subject": {"id": "user-123", "role": "user", "authenticated": true},
		"action": "devices.list_summary",
		"resource": {"type": "device_summaries"},
		"context": {},
	}
}

test_user_cannot_access_another_users_device if {
	not authz.allow with input as {
		"subject": {"id": "user-123", "role": "user", "authenticated": true},
		"action": "nodes.read_detail",
		"resource": {"type": "nodes", "id": "EAR-001", "owner_id": "user-456"},
		"context": {},
	}
}

test_provisioning_allowed_below_limit if {
	authz.allow with input as {
		"subject": {"id": "user-123", "role": "user", "authenticated": true},
		"action": "provisioning.create",
		"resource": {"type": "provisioning"},
		"context": {"pending_device_count": 2, "provisioning_limit": 3},
	}
}

test_provisioning_denied_at_limit if {
	not authz.allow with input as {
		"subject": {"id": "user-123", "role": "user", "authenticated": true},
		"action": "provisioning.create",
		"resource": {"type": "provisioning"},
		"context": {"pending_device_count": 3, "provisioning_limit": 3},
	}
}

test_unauthenticated_subject_is_denied if {
	not authz.allow with input as {
		"subject": {"id": "anonymous", "role": "admin", "authenticated": false},
		"action": "nodes.list",
		"resource": {"type": "nodes"},
		"context": {},
	}
}

test_viewer_can_read_analysis_scratch_but_not_write_or_delete if {
	authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "analysis.scratch.read",
		"resource": {"type": "analysis_scratch"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "analysis.scratch.write",
		"resource": {"type": "analysis_scratch"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "analysis.scratch.delete",
		"resource": {"type": "analysis_scratch", "id": "obj-1"},
		"context": {},
	}
}

test_admin_can_write_and_delete_analysis_scratch if {
	authz.allow with input as {
		"subject": {"id": "local-admin", "role": "admin", "authenticated": true},
		"action": "analysis.scratch.write",
		"resource": {"type": "analysis_scratch"},
		"context": {},
	}
	authz.allow with input as {
		"subject": {"id": "local-admin", "role": "admin", "authenticated": true},
		"action": "analysis.scratch.delete",
		"resource": {"type": "analysis_scratch", "id": "obj-1"},
		"context": {},
	}
}

test_only_authenticated_admin_can_delete_local_device if {
	request := {
		"subject": {"id": "local-admin", "role": "admin", "authenticated": true},
		"action": "nodes.delete",
		"resource": {"type": "nodes", "id": "EAR-001", "owner_id": "owner"},
		"context": {},
	}
	authz.allow with input as request
	every role in ["viewer", "user", "regional_service"] {
		subject := {"id": "owner", "role": role, "authenticated": true}
		not authz.allow with input as object.union(request, {"subject": subject})
	}
}

test_regional_service_can_update_lifecycle_and_installation if {
	every action in ["nodes.update_lifecycle", "nodes.update_installation"] {
		authz.allow with input as {
			"subject": {"id": "regional-service", "role": "regional_service", "authenticated": true},
			"action": action,
			"resource": {"type": "nodes", "id": "EAR-001"},
			"context": {},
		}
	}
	not authz.allow with input as {
		"subject": {"id": "regional-service", "role": "regional_service", "authenticated": true},
		"action": "nodes.delete",
		"resource": {"type": "nodes", "id": "EAR-001"},
		"context": {},
	}
	not authz.allow with input as {
		"subject": {"id": "local-viewer", "role": "viewer", "authenticated": true},
		"action": "nodes.update_lifecycle",
		"resource": {"type": "nodes", "id": "EAR-001"},
		"context": {},
	}
}

test_regional_ownership_import_is_local_admin_only if {
	request := {
		"subject": {"id": "local-admin", "role": "admin", "authenticated": true},
		"action": "ownership.import_regional",
		"resource": {"type": "nodes"},
		"context": {},
	}
	authz.allow with input as request
	every role in ["viewer", "user", "regional_service"] {
		subject := {"id": "regional-service", "role": role, "authenticated": true}
		not authz.allow with input as object.union(request, {"subject": subject})
	}
}
