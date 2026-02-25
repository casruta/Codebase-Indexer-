import { Logger } from './utils';
import { validateEmail } from './utils';

interface User {
  id: number;
  name: string;
  email: string;
}

export class UserService {
  private logger: Logger;

  constructor() {
    this.logger = new Logger('UserService');
  }

  async getUser(id: number): Promise<User> {
    this.logger.log(`Fetching user ${id}`);
    const response = await fetch(`/api/users/${id}`);
    return response.json();
  }

  async createUser(name: string, email: string): Promise<User> {
    if (!validateEmail(email)) {
      this.logger.error(`Invalid email: ${email}`);
      throw new Error('Invalid email');
    }
    this.logger.log(`Creating user: ${name}`);
    const response = await fetch('/api/users', {
      method: 'POST',
      body: JSON.stringify({ name, email }),
    });
    return response.json();
  }
}

export function createApiClient(baseUrl: string): UserService {
  return new UserService();
}
