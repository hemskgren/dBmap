# SP Hub Web

`src/hub.js` renders the shared Hub overview, compact Hub identity cards, and
accessible Overview / Integration subtabs. The host supplies its authenticated
JSON request function and can customize identity summaries and Overview content
to match its Hub profile. It renders profile-specific Integration content into
the provided panel. Authentication, session lifecycle, top-level navigation,
and integration operations remain with the host application.

`src/hub.css` owns the shared Hub tab presentation. Local and Regional Hub
applications can use the same structure while supplying their own Integration
panel content.
