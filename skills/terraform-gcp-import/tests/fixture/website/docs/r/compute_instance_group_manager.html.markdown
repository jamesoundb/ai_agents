---
subcategory: "Compute Engine"
description: |-
  Manages a VM instance template and regional/zonal instance group manager.
---

# google_compute_instance_group_manager

## Import

Instance group managers can be imported using any of these accepted formats:

```
* `projects/{{project}}/zones/{{zone}}/instanceGroupManagers/{{name}}`
* `{{project}}/{{zone}}/{{name}}`
* `{{project}}/{{name}}`
* `{{name}}`

In Terraform v1.5.0 and later, use an `import` block:

```tf
import {
  id = "projects/{{project}}/zones/{{zone}}/instanceGroupManagers/{{name}}"
  to = google_compute_instance_group_manager.default
}
```
