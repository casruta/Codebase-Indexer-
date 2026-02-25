import React from 'react';
import { UserService } from './api';
import { formatDate } from './utils';

interface AppProps {
  title: string;
}

export class App extends React.Component {
  private userService: UserService;

  constructor(props: AppProps) {
    super(props);
    this.userService = new UserService();
  }

  render() {
    return <div>{this.props.title}</div>;
  }
}

const UserCard = ({ user }) => {
  const created = formatDate(user.createdAt);
  return (
    <div>
      <h2>{user.name}</h2>
      <p>Joined: {created}</p>
    </div>
  );
};

export default App;
