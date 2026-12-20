import React from 'react';
import {createRoot} from 'react-dom/client';
import App from './src/App.jsx';
import './style.css';
import './src/product.css';
import '../packages/asl-canvas/src/stitch-theme.css';
createRoot(document.getElementById('root')).render(React.createElement(App));
