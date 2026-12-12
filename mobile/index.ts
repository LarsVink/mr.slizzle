import { registerRootComponent } from 'expo';
import './src/notifications'; // must load first: answers also arrive while the app is closed
import App from './App';

registerRootComponent(App);
