/** Who runs this service, for the public pages. Set LEGAL_NAME and CONTACT_EMAIL. */
export const legal = () => ({
  name: process.env.LEGAL_NAME || "[LEGAL_NAME not set]",
  email: process.env.CONTACT_EMAIL || "[CONTACT_EMAIL not set]",
});
