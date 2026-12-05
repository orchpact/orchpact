import { createRoot } from 'react-dom/client';
import WorkflowPublic from './WorkflowPublic.jsx';
import './release.css';

const endpoint = '/api' + window.location.pathname.replace(/\/$/, '');
createRoot(document.getElementById('root')).render(<WorkflowPublic endpoint={endpoint} />);
