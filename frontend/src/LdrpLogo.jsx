export default function LdrpLogo() {
  return (
    <img
      className="ldrp-brand-logo"
      src={`${import.meta.env.BASE_URL}ldrp-itr-logo.png`}
      width="48"
      height="48"
      alt="LDRP-ITR crest"
    />
  );
}
