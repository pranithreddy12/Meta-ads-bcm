/** Where ads may show, when that is less than the whole country. */
export type Area = { latitude: number; longitude: number; radius_km: number };

export const mapLink = (latitude: number, longitude: number) =>
  `https://www.openstreetmap.org/?mlat=${latitude}&mlon=${longitude}#map=11/${latitude}/${longitude}`;
