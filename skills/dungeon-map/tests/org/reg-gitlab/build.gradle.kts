group = "com.{ORG}"
plugins { `maven-publish` }
publishing {
  repositories {
    maven {
      url = uri("https://gitlab.com/api/v4/projects/4242/packages/maven")
    }
  }
}
