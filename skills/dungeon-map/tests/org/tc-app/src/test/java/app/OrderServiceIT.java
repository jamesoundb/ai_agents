import org.testcontainers.containers.GenericContainer;
import org.testcontainers.containers.PostgreSQLContainer;
import org.testcontainers.utility.DockerImageName;

class OrderServiceIT {
  GenericContainer<?> api = new GenericContainer<>(DockerImageName.parse("{HOST}/{ORG}/tilt-app:dev"));
  PostgreSQLContainer<?> db = new PostgreSQLContainer<>("postgres:16");
}
