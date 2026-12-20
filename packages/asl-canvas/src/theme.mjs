export function readTheme(doc,media){
  if(doc.documentElement.hasAttribute('data-ds-theme-source'))return doc.body.hasAttribute('data-ds-dark-theme')?'dark':'light';
  return media.matches?'dark':'light';
}
