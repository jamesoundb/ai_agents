---
subcategory: "Compute Engine"
description: |-
  Represents an Address resource.
---

# google_compute_address

Represents an Address resource.

## Import

Address can be imported using any of these accepted formats:

* `projects/{{project}}/regions/{{region}}/addresses/{{name}}`
* `{{project}}/{{region}}/{{name}}`
* `{{region}}/{{name}}`
* `{{name}}`

In Terraform v1.12.0 and later, use an [`identity` block](https://developer.hashicorp.com/terraform/language/block/import#identity) to import Address using identity values. For example:

```tf
import {
  identity = {
    name = "<-required value->"
    region = "<-optional value->"
    project = "<-optional value->"
  }
  to = google_compute_address.default
}
```

In Terraform v1.5.0 and later, use an [`import` block](https://developer.hashicorp.com/terraform/language/import) to import Address using one of the formats above. For example:

```tf
import {
  id = "projects/{{project}}/regions/{{region}}/addresses/{{name}}"
  to = google_compute_address.default
}
```

```
$ terraform import google_compute_address.default projects/{{project}}/regions/{{region}}/addresses/{{name}}
```
