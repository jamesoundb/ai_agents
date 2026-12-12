---
subcategory: "Cloud Storage"
description: |-
  Collection of resources to manage IAM policy for Cloud Storage Bucket.
---

# IAM policy for Cloud Storage Bucket

## Import

For all import syntaxes, the "resource in question" can take any of the following forms:

* b/{{name}}
* {{name}}

An `import` block (Terraform v1.5.0 and later) can be used to import IAM members:

```tf
import {
  id = "b/{{bucket}} roles/storage.objectViewer user:jane@example.com"
  to = google_storage_bucket_iam_member.editor
}
```

```tf
import {
  to = google_storage_bucket_iam_member.editor
  identity = {
    bucket = "my-bucket"
    role   = "roles/storage.objectViewer"
    member = "user:jane@example.com"
  }
}
```

```
$ terraform import google_storage_bucket_iam_binding.editor "b/{{bucket}} roles/storage.objectViewer"
```

```
$ terraform import google_storage_bucket_iam_policy.editor b/{{bucket}}
```

-> **Custom Roles** If you're importing a IAM resource with a custom role, use the full role name.
